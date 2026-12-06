"""Modelos de domínio do Life Agent (agenda, metas, perfil e diagnósticos)."""

from __future__ import annotations

from datetime import date, datetime, time
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

from app.config import TZ_SP


class ItemStatus(StrEnum):
    PENDENTE = "pendente"
    CONCLUIDO = "concluido"
    CANCELADO = "cancelado"


class ItemType(StrEnum):
    COMPROMISSO = "compromisso"
    BOLETO = "boleto"
    TAREFA = "tarefa"


STATUS_TO_CHECKBOX: dict[ItemStatus, str] = {
    ItemStatus.PENDENTE: "- [ ]",
    ItemStatus.CONCLUIDO: "- [x]",
    ItemStatus.CANCELADO: "- [-]",
}


class AgendaItem(BaseModel):
    """Item estruturado de agenda.md conforme docs/SPEC_AGENDA.md."""

    block_id: str = Field(..., pattern=r"^[a-z0-9]{6}$")
    status: ItemStatus = ItemStatus.PENDENTE
    title: str
    item_type: ItemType
    due_date: date | None = None
    due_time: time | None = None
    amount: str | None = None
    critica: bool = False
    dia_inteiro: bool = False
    ignorar_silencio: bool = False
    local: str | None = None
    obs: str | None = None
    recorrencia: str | None = None
    line_number: int | None = None
    raw_line: str | None = None

    @property
    def is_critical(self) -> bool:
        """Todo boleto é crítico; tarefa só é crítica com flag explícita."""
        return self.item_type == ItemType.BOLETO or self.critica

    def due_datetime(self, tz: ZoneInfo = TZ_SP) -> datetime | None:
        """Retorna datetime com timezone quando há data e hora."""
        if self.due_date is None or self.due_time is None:
            return None
        return datetime.combine(self.due_date, self.due_time, tzinfo=tz)

    def is_overdue(self, now: datetime) -> bool:
        """Retorna True se o item está pendente e seu prazo/horário já passou."""
        if self.status != ItemStatus.PENDENTE or self.due_date is None:
            return False
        now_local = now.astimezone(TZ_SP) if now.tzinfo else now.replace(tzinfo=TZ_SP)
        if self.due_time is not None:
            return datetime.combine(self.due_date, self.due_time, tzinfo=TZ_SP) < now_local
        return self.due_date < now_local.date()

    def to_markdown_line(self) -> str:
        """Serializa o item na forma canônica definida em docs/SPEC_AGENDA.md."""
        checkbox = STATUS_TO_CHECKBOX[self.status]
        segments: list[str] = [self.title.strip()]

        if self.due_date is not None:
            if self.due_time is not None:
                segments.append(
                    f"{self.due_date.isoformat()} {self.due_time.strftime('%H:%M')}"
                )
            else:
                segments.append(self.due_date.isoformat())

        segments.append(self.item_type.value)

        if self.amount:
            segments.append(self.amount.strip())
        if self.dia_inteiro:
            segments.append("dia-inteiro")
        if self.critica and self.item_type == ItemType.TAREFA:
            segments.append("critica")
        if self.ignorar_silencio:
            segments.append("ignorar-silencio")
        if self.local:
            segments.append(f"local: {self.local.strip()}")
        if self.obs:
            segments.append(f"obs: {self.obs.strip()}")
        if self.recorrencia:
            segments.append(f"recorrencia: {self.recorrencia.strip()}")

        body = " | ".join(segments)
        return f"{checkbox} {body} ^{self.block_id}"


class ParseError(BaseModel):
    """Erro de leitura em linha de arquivo .md — nunca descartado em silêncio."""

    file_name: str
    line_number: int
    raw_line: str
    reason: str


class ParseWarning(BaseModel):
    """Aviso não-bloqueante de leitura (ex.: recorrência futura, campo inválido no perfil)."""

    file_name: str
    line_number: int | None = None
    message: str


class AgendaReadResult(BaseModel):
    """Resultado completo da leitura de agenda.md."""

    items: list[AgendaItem] = Field(default_factory=list)
    errors: list[ParseError] = Field(default_factory=list)
    warnings: list[ParseWarning] = Field(default_factory=list)
    assigned_ids: list[str] = Field(default_factory=list)
    sync_conflicts: list[str] = Field(default_factory=list)


class GoalStatus(StrEnum):
    ATIVA = "ativa"
    CONCLUIDA = "concluida"
    ABANDONADA = "abandonada"


class GoalItem(BaseModel):
    """Meta registrada em metas.md."""

    block_id: str = Field(..., pattern=r"^[a-z0-9]{6}$")
    title: str
    status: GoalStatus = GoalStatus.ATIVA
    periodo: str | None = None
    prazo: date | None = None
    progresso: str | None = None
    principal: bool = False
    line_number: int | None = None
    raw_line: str | None = None

    def is_overdue(self, now: datetime) -> bool:
        if self.status != GoalStatus.ATIVA or self.prazo is None:
            return False
        now_local = now.astimezone(TZ_SP) if now.tzinfo else now.replace(tzinfo=TZ_SP)
        return self.prazo < now_local.date()

    def to_markdown_line(self) -> str:
        if self.status == GoalStatus.CONCLUIDA:
            checkbox = "- [x]"
        elif self.status == GoalStatus.ABANDONADA:
            checkbox = "- [-]"
        else:
            checkbox = "- [ ]"

        segments: list[str] = [self.title.strip()]
        if self.periodo:
            segments.append(f"periodo: {self.periodo.strip()}")
        if self.prazo:
            segments.append(f"prazo: {self.prazo.isoformat()}")
        segments.append(f"status: {self.status.value}")
        if self.progresso:
            segments.append(f"progresso: {self.progresso.strip()}")
        if self.principal:
            segments.append("principal")

        return f"{checkbox} {' | '.join(segments)} ^{self.block_id}"


class GoalsReadResult(BaseModel):
    """Resultado completo da leitura de metas.md."""

    goals: list[GoalItem] = Field(default_factory=list)
    errors: list[ParseError] = Field(default_factory=list)
    warnings: list[ParseWarning] = Field(default_factory=list)
    assigned_ids: list[str] = Field(default_factory=list)
    sync_conflicts: list[str] = Field(default_factory=list)


class UserProfile(BaseModel):
    """Preferências lidas de perfil.md (somente leitura para a LLM no MVP)."""

    timezone: str = "America/Sao_Paulo"
    acordar: time = time(7, 30)
    dormir: time = time(23, 0)
    silencio_inicio: time = time(23, 0)
    silencio_fim: time = time(7, 30)
    briefing_matinal: time = time(8, 30)
    checkin_noturno: time = time(21, 0)
    aviso_sem_hora: time = time(9, 0)
    tom: str = "neutro"
    raw_notes: str = ""


class ProfileReadResult(BaseModel):
    """Resultado da leitura de perfil.md com avisos de fallback para padrões."""

    profile: UserProfile = Field(default_factory=UserProfile)
    errors: list[ParseError] = Field(default_factory=list)
    warnings: list[ParseWarning] = Field(default_factory=list)
    sync_conflicts: list[str] = Field(default_factory=list)


class UndoRecord(BaseModel):
    """Registro de operação para suportar desfazer validado por block_id."""

    id: int | None = None
    file_name: str
    block_id: str
    operation: str  # "create", "update", "status_change"
    previous_line: str | None
    new_line: str
    created_at: datetime


class UndoResult(BaseModel):
    """Resultado de uma tentativa de desfazer."""

    success: bool
    message: str
    block_id: str | None = None
    current_line: str | None = None
    expected_line: str | None = None
