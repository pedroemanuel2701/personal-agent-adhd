"""Repositório Markdown (Obsidian) — parser estrito, escrita atômica e detecção de conflitos.

Implementa o contrato definido em docs/SPEC_AGENDA.md e os requisitos RF-ITM-01..14,
RF-PER-01..03 e RF-INT-01.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import string
import tempfile
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from app.models import (
    AgendaItem,
    AgendaReadResult,
    GoalItem,
    GoalsReadResult,
    GoalStatus,
    ItemStatus,
    ItemType,
    ParseError,
    ParseWarning,
    ProfileReadResult,
    UndoRecord,
    UndoResult,
    UserProfile,
)

_CHECKBOX_RE = re.compile(r"^- \[([ xX-])\]\s+(.*)$")
_TRAILING_CARET_RE = re.compile(r"\s+\^(\S+)$")
_VALID_BLOCK_ID_RE = re.compile(r"^[a-z0-9]{6}$")
_DATE_OR_DATETIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?$")
_AMOUNT_RE = re.compile(r"^R\$\s*(\d{1,3}(?:\.\d{3})*|\d+)(?:,(\d{2}))?$")
_TIME_HHMM_RE = re.compile(r"^(\d{2}):(\d{2})$")

_BLOCK_ID_ALPHABET = string.ascii_lowercase + string.digits
_UNDO_ALLOWED_FILES: frozenset[str] = frozenset({"agenda.md", "metas.md"})


def _collect_existing_ids(lines: list[str]) -> set[str]:
    """Coleta todos os ^block_id válidos presentes no arquivo bruto (inclusive linhas inválidas)."""
    ids: set[str] = set()
    for raw_line in lines:
        m_caret = _TRAILING_CARET_RE.search(raw_line.rstrip())
        if m_caret and _VALID_BLOCK_ID_RE.match(m_caret.group(1)):
            ids.add(m_caret.group(1))
    return ids

_CHECKBOX_TO_STATUS: dict[str, ItemStatus] = {
    " ": ItemStatus.PENDENTE,
    "x": ItemStatus.CONCLUIDO,
    "X": ItemStatus.CONCLUIDO,
    "-": ItemStatus.CANCELADO,
}

_CHECKBOX_TO_GOAL_STATUS: dict[str, GoalStatus] = {
    " ": GoalStatus.ATIVA,
    "x": GoalStatus.CONCLUIDA,
    "X": GoalStatus.CONCLUIDA,
    "-": GoalStatus.ABANDONADA,
}


def generate_block_id(existing_ids: set[str]) -> str:
    """Gera um block ID único de 6 caracteres alfanuméricos minúsculos."""
    for _ in range(1000):
        candidate = "".join(secrets.choice(_BLOCK_ID_ALPHABET) for _ in range(6))
        if candidate not in existing_ids:
            return candidate
    raise RuntimeError("Não foi possível gerar um block_id único após 1000 tentativas.")


def _validate_inline_text(
    value: str | None,
    field_name: str,
    *,
    required: bool = False,
) -> str | None:
    """Valida campos de texto inline contra quebras de linha e separador '|'."""
    if value is None:
        if required:
            raise ValueError(f"Campo '{field_name}' é obrigatório.")
        return None
    if "\n" in value or "\r" in value:
        raise ValueError(f"Campo '{field_name}' não pode conter quebras de linha.")
    if "|" in value:
        raise ValueError(f"Campo '{field_name}' não pode conter o caractere '|'.")
    cleaned = value.strip()
    if required and not cleaned:
        raise ValueError(f"Campo '{field_name}' não pode ficar vazio.")
    return cleaned or None


def _parse_hhmm(raw: str) -> time | None:
    match = _TIME_HHMM_RE.match(raw.strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour, minute)


def _parse_date_segment(raw: str) -> tuple[date | None, time | None, str | None]:
    """Tenta interpretar um segmento como data ou data+hora.

    Retorna (due_date, due_time, error_reason). Se o segmento não parecer uma data,
    retorna (None, None, None).
    """
    match = _DATE_OR_DATETIME_RE.match(raw)
    if not match:
        return None, None, None

    date_part, time_part = match.group(1), match.group(2)
    try:
        parsed_date = date.fromisoformat(date_part)
    except ValueError:
        return None, None, f"Data inexistente ou inválida: '{date_part}'"

    parsed_time: time | None = None
    if time_part is not None:
        parsed_time = _parse_hhmm(time_part)
        if parsed_time is None:
            return None, None, f"Horário inválido (esperado 00:00–23:59): '{time_part}'"

    return parsed_date, parsed_time, None


def _atomic_write_text(path: Path, content: str) -> None:
    """Escreve arquivo de forma atômica via arquivo temporário no mesmo diretório + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


class MarkdownRepository:
    """Gerencia leitura e escrita segura de agenda.md, metas.md e leitura de perfil.md."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = Path(vault_dir)
        self._lock = asyncio.Lock()

    @property
    def agenda_path(self) -> Path:
        return self.vault_dir / "agenda.md"

    @property
    def metas_path(self) -> Path:
        return self.vault_dir / "metas.md"

    @property
    def perfil_path(self) -> Path:
        return self.vault_dir / "perfil.md"

    def detect_sync_conflicts(self) -> list[str]:
        """Detecta arquivos *.sync-conflict* no diretório do vault (RF-INT-01)."""
        if not self.vault_dir.exists():
            return []
        conflicts = [
            str(p.relative_to(self.vault_dir)).replace("\\", "/")
            for p in self.vault_dir.rglob("*.sync-conflict*")
            if p.is_file()
        ]
        return sorted(conflicts)

    def _read_lines(self, path: Path) -> list[str]:
        if not path.exists():
            return []
        return path.read_text(encoding="utf-8").splitlines()

    # -------------------------------------------------------------------------
    # agenda.md
    # -------------------------------------------------------------------------

    async def read_agenda(self, auto_assign_ids: bool = True) -> AgendaReadResult:
        """Lê e valida agenda.md conforme docs/SPEC_AGENDA.md.

        Itens válidos adicionados manualmente sem ^block_id recebem um ID automaticamente
        (escrita atômica), preservando intacto o restante do arquivo.
        """
        async with self._lock:
            return self._read_agenda_unlocked(auto_assign_ids=auto_assign_ids)

    def _read_agenda_unlocked(self, auto_assign_ids: bool = True) -> AgendaReadResult:
        conflicts = self.detect_sync_conflicts()
        lines = self._read_lines(self.agenda_path)
        if not lines:
            return AgendaReadResult(sync_conflicts=conflicts)

        # Primeiro passo: coletar block IDs existentes para evitar colisões na geração.
        existing_ids = _collect_existing_ids(lines)

        items: list[AgendaItem] = []
        errors: list[ParseError] = []
        warnings: list[ParseWarning] = []
        assigned_ids: list[str] = []
        seen_ids: dict[str, int] = {}
        updated_lines = list(lines)
        file_modified = False

        for idx, raw_line in enumerate(lines):
            line_number = idx + 1
            stripped_right = raw_line.rstrip()
            match_cb = _CHECKBOX_RE.match(stripped_right)
            if not match_cb:
                # Linhas sem checkbox são ignoradas silenciosamente (SPEC_AGENDA §1).
                continue

            status = _CHECKBOX_TO_STATUS[match_cb.group(1)]
            body = match_cb.group(2).strip()

            block_id: str | None = None
            m_caret = _TRAILING_CARET_RE.search(body)
            if m_caret:
                candidate_id = m_caret.group(1)
                if not _VALID_BLOCK_ID_RE.match(candidate_id):
                    errors.append(
                        ParseError(
                            file_name="agenda.md",
                            line_number=line_number,
                            raw_line=raw_line,
                            reason=(
                                f"Block ID inválido '^{candidate_id}' "
                                "(esperado ^ seguido de 6 caracteres alfanuméricos minúsculos)."
                            ),
                        )
                    )
                    continue
                block_id = candidate_id
                body = body[: m_caret.start()].strip()

            if block_id is not None and block_id in seen_ids:
                errors.append(
                    ParseError(
                        file_name="agenda.md",
                        line_number=line_number,
                        raw_line=raw_line,
                        reason=(
                            f"Block ID duplicado '^{block_id}' "
                            f"(já utilizado na linha {seen_ids[block_id]})."
                        ),
                    )
                )
                continue

            item, err_reason, line_warnings = self._parse_agenda_body(
                status=status,
                body=body,
                block_id=block_id,
                line_number=line_number,
                raw_line=raw_line,
            )

            if err_reason is not None:
                errors.append(
                    ParseError(
                        file_name="agenda.md",
                        line_number=line_number,
                        raw_line=raw_line,
                        reason=err_reason,
                    )
                )
                continue

            assert item is not None
            warnings.extend(line_warnings)

            if block_id is None:
                new_id = generate_block_id(existing_ids)
                existing_ids.add(new_id)
                item.block_id = new_id
                if auto_assign_ids:
                    new_raw = f"{stripped_right} ^{new_id}"
                    updated_lines[idx] = new_raw
                    item.raw_line = new_raw
                    assigned_ids.append(new_id)
                    file_modified = True
                block_id = new_id

            seen_ids[block_id] = line_number
            items.append(item)

        if file_modified:
            content = "\n".join(updated_lines) + "\n"
            _atomic_write_text(self.agenda_path, content)

        return AgendaReadResult(
            items=items,
            errors=errors,
            warnings=warnings,
            assigned_ids=assigned_ids,
            sync_conflicts=conflicts,
        )

    def _parse_agenda_body(
        self,
        *,
        status: ItemStatus,
        body: str,
        block_id: str | None,
        line_number: int,
        raw_line: str,
    ) -> tuple[AgendaItem | None, str | None, list[ParseWarning]]:
        raw_segments = [seg.strip() for seg in body.split("|")]
        if not raw_segments or not raw_segments[0]:
            return None, "Título do item ausente.", []

        title = raw_segments[0]
        rest = raw_segments[1:]

        item_type: ItemType | None = None
        due_date: date | None = None
        due_time: time | None = None
        amount: str | None = None
        critica = False
        dia_inteiro = False
        ignorar_silencio = False
        local: str | None = None
        obs: str | None = None
        recorrencia: str | None = None
        warnings: list[ParseWarning] = []

        for seg in rest:
            if not seg:
                return None, "Segmento vazio entre separadores '|'.", []

            seg_lower = seg.lower()

            # 1. Tipo
            if seg_lower in {t.value for t in ItemType}:
                if item_type is not None:
                    return None, f"Tipo duplicado na linha: '{seg}'.", []
                item_type = ItemType(seg_lower)
                continue

            # 2. Data / Data+Hora
            p_date, p_time, date_err = _parse_date_segment(seg)
            if date_err is not None:
                return None, date_err, []
            if p_date is not None:
                if due_date is not None:
                    return None, f"Data/hora duplicada na linha: '{seg}'.", []
                due_date = p_date
                due_time = p_time
                continue

            # 3. Valor monetário (R$)
            if _AMOUNT_RE.match(seg):
                if amount is not None:
                    return None, f"Valor monetário duplicado: '{seg}'.", []
                amount = seg
                continue

            # 4. Flags simples
            if seg_lower in {"critica", "crítica"}:
                critica = True
                continue
            if seg_lower == "dia-inteiro":
                dia_inteiro = True
                continue
            if seg_lower in {"ignorar-silencio", "ignorar-silêncio"}:
                ignorar_silencio = True
                continue

            # 5. Chave-valor
            if ":" in seg:
                key, value = seg.split(":", 1)
                key_norm = key.strip().lower()
                val_norm = value.strip()
                if not val_norm:
                    return None, f"Valor vazio para campo '{key_norm}:'.", []
                if key_norm == "local":
                    local = val_norm
                    continue
                if key_norm == "obs":
                    obs = val_norm
                    continue
                if key_norm in {"recorrencia", "recorrência"}:
                    recorrencia = val_norm
                    warnings.append(
                        ParseWarning(
                            file_name="agenda.md",
                            line_number=line_number,
                            message=(
                                f"Linha {line_number}: campo 'recorrencia' preservado, "
                                "mas recorrência automática ainda não está ativa nesta fase."
                            ),
                        )
                    )
                    continue

            return None, f"Segmento não reconhecido: '{seg}'.", []

        # Validações obrigatórias por tipo (SPEC_AGENDA §2.2)
        if item_type is None:
            return (
                None,
                "Tipo ausente (esperado: 'compromisso', 'boleto' ou 'tarefa').",
                [],
            )

        if item_type == ItemType.COMPROMISSO:
            if due_date is None:
                return None, "Compromisso exige data (YYYY-MM-DD HH:MM ou YYYY-MM-DD | dia-inteiro).", []
            if due_time is None and not dia_inteiro:
                return (
                    None,
                    "Compromisso sem hora exige a tag 'dia-inteiro' ou horário HH:MM.",
                    [],
                )
            if due_time is not None and dia_inteiro:
                return (
                    None,
                    "Compromisso não pode ter horário marcado e tag 'dia-inteiro' ao mesmo tempo.",
                    [],
                )
        elif item_type == ItemType.BOLETO:
            if due_date is None:
                return None, "Boleto exige data de vencimento (YYYY-MM-DD).", []

        # Placeholder temporário se ainda não tem block_id (será substituído logo após)
        temp_id = block_id or "000000"
        item = AgendaItem(
            block_id=temp_id,
            status=status,
            title=title,
            item_type=item_type,
            due_date=due_date,
            due_time=due_time,
            amount=amount,
            critica=critica,
            dia_inteiro=dia_inteiro,
            ignorar_silencio=ignorar_silencio,
            local=local,
            obs=obs,
            recorrencia=recorrencia,
            line_number=line_number,
            raw_line=raw_line,
        )
        return item, None, warnings

    async def create_agenda_item(
        self,
        *,
        title: str,
        item_type: ItemType,
        due_date: date | None = None,
        due_time: time | None = None,
        amount: str | None = None,
        critica: bool = False,
        dia_inteiro: bool = False,
        ignorar_silencio: bool = False,
        local: str | None = None,
        obs: str | None = None,
        recorrencia: str | None = None,
    ) -> tuple[AgendaItem, str, list[str]]:
        """Cria um novo item em agenda.md de forma atômica.

        Retorna (item_criado, nova_linha, sync_conflicts).
        """
        async with self._lock:
            self._read_agenda_unlocked(auto_assign_ids=True)
            lines = self._read_lines(self.agenda_path)
            existing_ids = _collect_existing_ids(lines)
            new_id = generate_block_id(existing_ids)

            clean_title = _validate_inline_text(title, "title", required=True)
            assert clean_title is not None
            clean_amount = _validate_inline_text(amount, "valor")
            clean_local = _validate_inline_text(local, "local")
            clean_obs = _validate_inline_text(obs, "obs")
            clean_recorrencia = _validate_inline_text(recorrencia, "recorrencia")

            item = AgendaItem(
                block_id=new_id,
                status=ItemStatus.PENDENTE,
                title=clean_title,
                item_type=item_type,
                due_date=due_date,
                due_time=due_time,
                amount=clean_amount,
                critica=critica,
                dia_inteiro=dia_inteiro,
                ignorar_silencio=ignorar_silencio,
                local=clean_local,
                obs=clean_obs,
                recorrencia=clean_recorrencia,
            )

            # Revalida contra o próprio parser para garantir aderência estrita ao contrato
            new_line = item.to_markdown_line()
            _, err_reason, _ = self._parse_agenda_body(
                status=item.status,
                body=new_line[6 : new_line.rfind(" ^")],
                block_id=item.block_id,
                line_number=0,
                raw_line=new_line,
            )
            if err_reason is not None:
                raise ValueError(f"Item inválido segundo SPEC_AGENDA: {err_reason}")

            lines = self._read_lines(self.agenda_path)
            if not lines:
                lines = ["# Agenda", ""]
            lines.append(new_line)
            item.line_number = len(lines)
            item.raw_line = new_line

            _atomic_write_text(self.agenda_path, "\n".join(lines) + "\n")
            return item, new_line, self.detect_sync_conflicts()

    async def update_agenda_item(
        self,
        block_id: str,
        *,
        status: ItemStatus | None = None,
        title: str | None = None,
        item_type: ItemType | None = None,
        due_date: date | None = None,
        clear_due_date: bool = False,
        due_time: time | None = None,
        clear_due_time: bool = False,
        amount: str | None = None,
        critica: bool | None = None,
        dia_inteiro: bool | None = None,
        ignorar_silencio: bool | None = None,
        local: str | None = None,
        obs: str | None = None,
    ) -> tuple[AgendaItem, str, str, list[str]]:
        """Atualiza um item existente pelo block_id preservando o restante do arquivo.

        Retorna (item_atualizado, previous_line, new_line, sync_conflicts).
        """
        async with self._lock:
            result = self._read_agenda_unlocked(auto_assign_ids=True)
            target = next((it for it in result.items if it.block_id == block_id), None)
            if target is None or target.line_number is None:
                raise KeyError(f"Item com block_id '^{block_id}' não encontrado em agenda.md.")

            lines = self._read_lines(self.agenda_path)
            idx = target.line_number - 1
            previous_line = lines[idx]

            updated = target.model_copy(deep=True)
            if status is not None:
                updated.status = status
            if title is not None:
                clean_title = _validate_inline_text(title, "title", required=True)
                assert clean_title is not None
                updated.title = clean_title
            if item_type is not None:
                updated.item_type = item_type
            if clear_due_date:
                updated.due_date = None
                updated.due_time = None
            elif due_date is not None:
                updated.due_date = due_date
            if clear_due_time:
                updated.due_time = None
            elif due_time is not None:
                updated.due_time = due_time
                if dia_inteiro is None and updated.dia_inteiro:
                    updated.dia_inteiro = False
            if amount is not None:
                updated.amount = _validate_inline_text(amount, "valor")
            if critica is not None:
                updated.critica = critica
            if dia_inteiro is not None:
                updated.dia_inteiro = dia_inteiro
                if dia_inteiro:
                    updated.due_time = None
            if ignorar_silencio is not None:
                updated.ignorar_silencio = ignorar_silencio
            if local is not None:
                updated.local = _validate_inline_text(local, "local")
            if obs is not None:
                updated.obs = _validate_inline_text(obs, "obs")

            new_line = updated.to_markdown_line()
            _, err_reason, _ = self._parse_agenda_body(
                status=updated.status,
                body=new_line[6 : new_line.rfind(" ^")],
                block_id=updated.block_id,
                line_number=target.line_number,
                raw_line=new_line,
            )
            if err_reason is not None:
                raise ValueError(f"Alteração resultaria em item inválido: {err_reason}")

            lines[idx] = new_line
            updated.raw_line = new_line
            _atomic_write_text(self.agenda_path, "\n".join(lines) + "\n")
            return updated, previous_line, new_line, self.detect_sync_conflicts()

    # -------------------------------------------------------------------------
    # metas.md
    # -------------------------------------------------------------------------

    async def read_goals(self, auto_assign_ids: bool = True) -> GoalsReadResult:
        """Lê e valida metas.md."""
        async with self._lock:
            return self._read_goals_unlocked(auto_assign_ids=auto_assign_ids)

    def _read_goals_unlocked(self, auto_assign_ids: bool = True) -> GoalsReadResult:
        conflicts = self.detect_sync_conflicts()
        lines = self._read_lines(self.metas_path)
        if not lines:
            return GoalsReadResult(sync_conflicts=conflicts)

        existing_ids = _collect_existing_ids(lines)

        goals: list[GoalItem] = []
        errors: list[ParseError] = []
        warnings: list[ParseWarning] = []
        assigned_ids: list[str] = []
        seen_ids: dict[str, int] = {}
        updated_lines = list(lines)
        file_modified = False

        for idx, raw_line in enumerate(lines):
            line_number = idx + 1
            stripped_right = raw_line.rstrip()
            match_cb = _CHECKBOX_RE.match(stripped_right)
            if not match_cb:
                continue

            cb_status = _CHECKBOX_TO_GOAL_STATUS[match_cb.group(1)]
            body = match_cb.group(2).strip()

            block_id: str | None = None
            m_caret = _TRAILING_CARET_RE.search(body)
            if m_caret:
                candidate_id = m_caret.group(1)
                if not _VALID_BLOCK_ID_RE.match(candidate_id):
                    errors.append(
                        ParseError(
                            file_name="metas.md",
                            line_number=line_number,
                            raw_line=raw_line,
                            reason=f"Block ID inválido '^{candidate_id}'.",
                        )
                    )
                    continue
                block_id = candidate_id
                body = body[: m_caret.start()].strip()

            if block_id is not None and block_id in seen_ids:
                errors.append(
                    ParseError(
                        file_name="metas.md",
                        line_number=line_number,
                        raw_line=raw_line,
                        reason=(
                            f"Block ID duplicado '^{block_id}' "
                            f"(já utilizado na linha {seen_ids[block_id]})."
                        ),
                    )
                )
                continue

            segments = [seg.strip() for seg in body.split("|")]
            if not segments or not segments[0]:
                errors.append(
                    ParseError(
                        file_name="metas.md",
                        line_number=line_number,
                        raw_line=raw_line,
                        reason="Título da meta ausente.",
                    )
                )
                continue

            title = segments[0]
            status = cb_status
            periodo: str | None = None
            prazo: date | None = None
            progresso: str | None = None
            principal = False
            parse_err: str | None = None

            for seg in segments[1:]:
                if not seg:
                    parse_err = "Segmento vazio entre separadores '|'."
                    break
                seg_lower = seg.lower()
                if seg_lower == "principal":
                    principal = True
                    continue
                if ":" in seg:
                    key, val = seg.split(":", 1)
                    k_norm = key.strip().lower()
                    v_norm = val.strip()
                    if not v_norm:
                        parse_err = f"Valor vazio para campo '{k_norm}:'."
                        break
                    if k_norm in {"periodo", "período"}:
                        periodo = v_norm
                        continue
                    if k_norm == "prazo":
                        try:
                            prazo = date.fromisoformat(v_norm)
                        except ValueError:
                            parse_err = f"Data de prazo inválida: '{v_norm}'."
                            break
                        continue
                    if k_norm == "status":
                        v_lower = v_norm.lower()
                        if v_lower in {"ativa", "concluida", "concluída", "abandonada"}:
                            status = GoalStatus(v_lower.replace("í", "i"))
                            continue
                        parse_err = f"Status de meta inválido: '{v_norm}'."
                        break
                    if k_norm == "progresso":
                        progresso = v_norm
                        continue

                parse_err = f"Segmento não reconhecido em metas.md: '{seg}'."
                break

            if parse_err is not None:
                errors.append(
                    ParseError(
                        file_name="metas.md",
                        line_number=line_number,
                        raw_line=raw_line,
                        reason=parse_err,
                    )
                )
                continue

            if block_id is None:
                new_id = generate_block_id(existing_ids)
                existing_ids.add(new_id)
                block_id = new_id
                if auto_assign_ids:
                    new_raw = f"{stripped_right} ^{new_id}"
                    updated_lines[idx] = new_raw
                    raw_line = new_raw
                    assigned_ids.append(new_id)
                    file_modified = True

            seen_ids[block_id] = line_number
            goals.append(
                GoalItem(
                    block_id=block_id,
                    title=title,
                    status=status,
                    periodo=periodo,
                    prazo=prazo,
                    progresso=progresso,
                    principal=principal,
                    line_number=line_number,
                    raw_line=raw_line,
                )
            )

        if file_modified:
            _atomic_write_text(self.metas_path, "\n".join(updated_lines) + "\n")

        return GoalsReadResult(
            goals=goals,
            errors=errors,
            warnings=warnings,
            assigned_ids=assigned_ids,
            sync_conflicts=conflicts,
        )

    async def upsert_goal(
        self,
        *,
        block_id: str | None = None,
        title: str | None = None,
        status: GoalStatus | None = None,
        periodo: str | None = None,
        prazo: date | None = None,
        progresso: str | None = None,
        principal: bool | None = None,
    ) -> tuple[GoalItem, str | None, str, list[str]]:
        """Cria ou atualiza uma meta em metas.md de forma atômica.

        Retorna (goal, previous_line, new_line, sync_conflicts).
        """
        async with self._lock:
            result = self._read_goals_unlocked(auto_assign_ids=True)
            lines = self._read_lines(self.metas_path)

            if block_id is None:
                clean_title = _validate_inline_text(title, "title", required=True)
                assert clean_title is not None
                clean_periodo = _validate_inline_text(periodo, "periodo")
                clean_progresso = _validate_inline_text(progresso, "progresso")

                existing_ids = _collect_existing_ids(lines)
                new_id = generate_block_id(existing_ids)
                goal = GoalItem(
                    block_id=new_id,
                    title=clean_title,
                    status=status or GoalStatus.ATIVA,
                    periodo=clean_periodo,
                    prazo=prazo,
                    progresso=clean_progresso,
                    principal=bool(principal),
                )
                new_line = goal.to_markdown_line()
                self._validate_goal_markdown_line(new_line)
                if not lines:
                    lines = ["# Metas", ""]
                lines.append(new_line)
                goal.line_number = len(lines)
                goal.raw_line = new_line
                _atomic_write_text(self.metas_path, "\n".join(lines) + "\n")
                return goal, None, new_line, self.detect_sync_conflicts()

            target = next((g for g in result.goals if g.block_id == block_id), None)
            if target is None or target.line_number is None:
                raise KeyError(f"Meta com block_id '^{block_id}' não encontrada em metas.md.")

            idx = target.line_number - 1
            previous_line = lines[idx]
            updated = target.model_copy(deep=True)
            if title is not None:
                clean_title = _validate_inline_text(title, "title", required=True)
                assert clean_title is not None
                updated.title = clean_title
            if status is not None:
                updated.status = status
            if periodo is not None:
                updated.periodo = _validate_inline_text(periodo, "periodo")
            if prazo is not None:
                updated.prazo = prazo
            if progresso is not None:
                updated.progresso = _validate_inline_text(progresso, "progresso")
            if principal is not None:
                updated.principal = principal

            new_line = updated.to_markdown_line()
            self._validate_goal_markdown_line(new_line)
            lines[idx] = new_line
            updated.raw_line = new_line
            _atomic_write_text(self.metas_path, "\n".join(lines) + "\n")
            return updated, previous_line, new_line, self.detect_sync_conflicts()

    def _validate_goal_markdown_line(self, line: str) -> None:
        """Revalida uma linha serializada de metas.md antes de gravar em disco."""
        match_cb = _CHECKBOX_RE.match(line.rstrip())
        if not match_cb:
            raise ValueError("Linha de meta inválida: checkbox ausente.")
        body = match_cb.group(2).strip()
        m_caret = _TRAILING_CARET_RE.search(body)
        if not m_caret or not _VALID_BLOCK_ID_RE.match(m_caret.group(1)):
            raise ValueError("Linha de meta inválida: block_id ausente ou malformado.")
        body = body[: m_caret.start()].strip()
        segments = [seg.strip() for seg in body.split("|")]
        if not segments or not segments[0]:
            raise ValueError("Linha de meta inválida: título ausente.")
        for seg in segments[1:]:
            if not seg:
                raise ValueError("Linha de meta inválida: segmento vazio.")
            if seg.lower() == "principal":
                continue
            if ":" in seg:
                k, v = seg.split(":", 1)
                if k.strip().lower() in {"periodo", "período", "prazo", "status", "progresso"} and v.strip():
                    continue
            raise ValueError(f"Linha de meta inválida: segmento não reconhecido '{seg}'.")

    # -------------------------------------------------------------------------
    # perfil.md (SOMENTE LEITURA no MVP — RF-PER-02)
    # -------------------------------------------------------------------------

    async def read_profile(self) -> ProfileReadResult:
        """Lê perfil.md (somente leitura). Campos ausentes ou inválidos voltam ao padrão com aviso."""
        async with self._lock:
            return self._read_profile_unlocked()

    def _read_profile_unlocked(self) -> ProfileReadResult:
        conflicts = self.detect_sync_conflicts()
        defaults = UserProfile()
        warnings: list[ParseWarning] = []
        errors: list[ParseError] = []

        if not self.perfil_path.exists():
            warnings.append(
                ParseWarning(
                    file_name="perfil.md",
                    message="perfil.md não encontrado; usando preferências padrão.",
                )
            )
            return ProfileReadResult(
                profile=defaults,
                errors=errors,
                warnings=warnings,
                sync_conflicts=conflicts,
            )

        raw_text = self.perfil_path.read_text(encoding="utf-8")
        frontmatter: dict[str, object] = {}
        body_notes = raw_text

        if raw_text.startswith("---"):
            parts = raw_text.split("---", 2)
            if len(parts) >= 3:
                fm_raw = parts[1]
                body_notes = parts[2].strip()
                try:
                    loaded = yaml.safe_load(fm_raw)
                    if loaded is None:
                        frontmatter = {}
                    elif isinstance(loaded, dict):
                        frontmatter = loaded
                    else:
                        errors.append(
                            ParseError(
                                file_name="perfil.md",
                                line_number=1,
                                raw_line="---",
                                reason="Frontmatter YAML de perfil.md deve ser um mapeamento chave: valor.",
                            )
                        )
                except yaml.YAMLError as exc:
                    errors.append(
                        ParseError(
                            file_name="perfil.md",
                            line_number=1,
                            raw_line="---",
                            reason=f"Frontmatter YAML inválido em perfil.md: {exc}",
                        )
                    )
            else:
                errors.append(
                    ParseError(
                        file_name="perfil.md",
                        line_number=1,
                        raw_line="---",
                        reason="Frontmatter YAML não fechado com '---' em perfil.md.",
                    )
                )

        # Timezone
        tz_val = frontmatter.get("timezone")
        tz_str = defaults.timezone
        if tz_val is not None:
            try:
                ZoneInfo(str(tz_val))
                tz_str = str(tz_val)
            except ZoneInfoNotFoundError:
                warnings.append(
                    ParseWarning(
                        file_name="perfil.md",
                        message=(
                            f"Campo 'timezone' inválido ('{tz_val}'); "
                            f"usando padrão '{defaults.timezone}'."
                        ),
                    )
                )

        def _extract_time(field_name: str, fallback: time) -> time:
            val = frontmatter.get(field_name)
            if val is None:
                return fallback
            parsed = _parse_hhmm(str(val))
            if parsed is None:
                warnings.append(
                    ParseWarning(
                        file_name="perfil.md",
                        message=(
                            f"Campo '{field_name}' inválido ('{val}'); "
                            f"usando padrão '{fallback.strftime('%H:%M')}'."
                        ),
                    )
                )
                return fallback
            return parsed

        acordar = _extract_time("acordar", defaults.acordar)
        dormir = _extract_time("dormir", defaults.dormir)
        # RF-PER-01: se janela de silêncio estiver ausente, usa dormir → acordar
        silencio_inicio = _extract_time("silencio_inicio", dormir)
        silencio_fim = _extract_time("silencio_fim", acordar)
        briefing_matinal = _extract_time("briefing_matinal", defaults.briefing_matinal)
        checkin_noturno = _extract_time("checkin_noturno", defaults.checkin_noturno)
        aviso_sem_hora = _extract_time("aviso_sem_hora", defaults.aviso_sem_hora)

        tom_raw = frontmatter.get("tom")
        tom = str(tom_raw).strip() if tom_raw is not None and str(tom_raw).strip() else defaults.tom

        profile = UserProfile(
            timezone=tz_str,
            acordar=acordar,
            dormir=dormir,
            silencio_inicio=silencio_inicio,
            silencio_fim=silencio_fim,
            briefing_matinal=briefing_matinal,
            checkin_noturno=checkin_noturno,
            aviso_sem_hora=aviso_sem_hora,
            tom=tom,
            raw_notes=body_notes,
        )

        return ProfileReadResult(
            profile=profile,
            errors=errors,
            warnings=warnings,
            sync_conflicts=conflicts,
        )

    # -------------------------------------------------------------------------
    # Undo validado por block_id (SPEC_AGENDA §4.3 & RF-ITM-12)
    # -------------------------------------------------------------------------

    async def apply_undo(self, record: UndoRecord) -> UndoResult:
        """Reverte a alteração registrada em record se a linha atual ainda for igual a new_line."""
        if record.file_name not in _UNDO_ALLOWED_FILES:
            return UndoResult(
                success=False,
                message=(
                    f"Arquivo '{record.file_name}' não é permitido para undo "
                    "(permitidos: agenda.md, metas.md)."
                ),
                block_id=record.block_id,
            )

        path = self.vault_dir / record.file_name
        id_pattern = re.compile(rf"\s+\^{re.escape(record.block_id)}$")

        async with self._lock:
            if not path.exists():
                return UndoResult(
                    success=False,
                    message=f"Arquivo '{record.file_name}' não encontrado para desfazer.",
                    block_id=record.block_id,
                )

            lines = self._read_lines(path)
            matched_indices = [
                i for i, line in enumerate(lines) if id_pattern.search(line.rstrip())
            ]

            if not matched_indices:
                return UndoResult(
                    success=False,
                    message=(
                        f"Não foi possível desfazer: o item '^{record.block_id}' "
                        f"não existe mais em '{record.file_name}' (possível edição manual)."
                    ),
                    block_id=record.block_id,
                    expected_line=record.new_line,
                )

            if len(matched_indices) > 1:
                line_nums = ", ".join(str(i + 1) for i in matched_indices)
                return UndoResult(
                    success=False,
                    message=(
                        f"Não foi possível desfazer: block ID '^{record.block_id}' está "
                        f"duplicado em '{record.file_name}' (linhas {line_nums})."
                    ),
                    block_id=record.block_id,
                )

            target_idx = matched_indices[0]

            current_line = lines[target_idx].rstrip()
            expected_line = record.new_line.rstrip()
            if current_line != expected_line:
                return UndoResult(
                    success=False,
                    message=(
                        f"Não foi possível desfazer: o item '^{record.block_id}' foi "
                        "alterado manualmente após a última ação do agente."
                    ),
                    block_id=record.block_id,
                    current_line=current_line,
                    expected_line=expected_line,
                )

            if record.operation == "create" and record.previous_line is None:
                del lines[target_idx]
            elif record.previous_line is not None:
                lines[target_idx] = record.previous_line
            else:
                return UndoResult(
                    success=False,
                    message="Registro de undo inconsistente: previous_line ausente.",
                    block_id=record.block_id,
                )

            content = ("\n".join(lines) + "\n") if lines else ""
            _atomic_write_text(path, content)
            return UndoResult(
                success=True,
                message=f"Última alteração no item '^{record.block_id}' desfeita com sucesso.",
                block_id=record.block_id,
            )
