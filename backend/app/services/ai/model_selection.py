"""Server-side model-option rules shared by Student and Teacher AI scoring (production program, Phase 1 slice 1).

PURE: no I/O, no database, no settings. The caller (a later registry loader) gathers `OptionFacts` from ai_model_task_bindings /
ai_model_versions / the Ollama digest probe, and this module decides - for one audience - which options are shown, which are
selectable, and whether a client-supplied option id may be used. The client never supplies status, badge, version or digest: it can
only name an option id, and everything else here is computed from server-side facts (Day 5-6 design B7).

Nothing in the application imports this module yet; it changes no production behaviour.
"""

from dataclasses import dataclass
from enum import StrEnum

from app.models.enums import AiModelOrigin, AiModelStatus

BADGE_RECOMMENDED = "Khuyến nghị"
BADGE_IN_DEVELOPMENT = "Đang phát triển"


class Audience(StrEnum):
    STUDENT = "student"
    TEACHER = "teacher"


class SelectionError(Exception):
    """Fixed, machine-readable refusal; `code` is part of the API contract, `message` is shown to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class OptionFacts:
    """Server-side facts about one binding (task fixed by the caller). Built from the registry, never from client input."""

    option_id: str
    display_name: str                       # e.g. "Qwen3:8B"
    version_id: str
    status: AiModelStatus
    origin: AiModelOrigin
    is_baseline: bool
    binding_active: bool
    is_default: bool
    selectable_by_students: bool
    selectable_by_teachers: bool
    registered_digest: str | None           # artifact_digest stored in the (frozen) registry row
    installed_digest: str | None            # digest the provider reports right now; None = provider unreachable / tag missing
    contract_valid: bool                    # serving-contract + prompt-profile hashes match the code (compatibility checks)
    is_training_checkpoint: bool = False    # mutable/in-progress artifact: never servable
    evaluation_passed: bool = True          # Master 4.2: a non-baseline model must have a PASSED evaluation (the baseline is exempt); set by the registry loader
    serving_enabled: bool = True            # global kill switch for this option (False = disabled by the operator)
    # identity carried through to the execution record (never taken from the client)
    model_key: str = ""
    version_label: str = ""
    artifact_ref: str = ""                  # provider tag, e.g. the Ollama tag
    config_sha256: str = ""


@dataclass(frozen=True)
class Option:
    option_id: str
    display_name: str
    badge: str | None
    label: str
    selectable: bool
    disabled_reason: str | None
    recommended: bool = False


def _reason(f: OptionFacts, audience: Audience) -> tuple[str, str] | None:
    """First reason (code, message) why the option cannot receive live requests, or None when it can."""
    if f.is_training_checkpoint:
        return "training_output", "Mô hình đang được huấn luyện hoặc chưa phải sản phẩm cố định."
    if f.status != AiModelStatus.ACTIVE:
        return "not_active", "Mô hình chưa được phê duyệt để phục vụ."
    if not f.serving_enabled:
        return "serving_disabled", "Mô hình đang tạm tắt."
    if not f.binding_active:
        return "binding_inactive", "Mô hình không khả dụng cho tác vụ này."
    allowed = f.selectable_by_students if audience == Audience.STUDENT else f.selectable_by_teachers
    if not (allowed or f.is_default):
        return "not_for_audience", "Mô hình không dành cho vai trò của bạn."
    if not f.is_baseline and not f.evaluation_passed:
        return "evaluation_not_passed", "Mô hình chưa vượt qua đánh giá."
    if not f.contract_valid:
        return "contract_mismatch", "Mô hình không tương thích với cấu hình chấm điểm hiện tại."
    if not f.registered_digest or not f.installed_digest:
        return "digest_unavailable", "Không xác minh được phiên bản mô hình."
    if f.installed_digest != f.registered_digest:
        return "stale_digest", "Phiên bản mô hình đã thay đổi so với bản đã phê duyệt."
    return None


def _badge(f: OptionFacts, selectable: bool) -> str | None:
    if selectable and f.is_baseline and f.is_default:
        return BADGE_RECOMMENDED
    if f.origin in (AiModelOrigin.TRAINING_OUTPUT, AiModelOrigin.TRAINING_CHECKPOINT) and not selectable:
        return BADGE_IN_DEVELOPMENT
    return None


# Presentation only (never identity): the registry stores the raw provider tag as display name ("qwen3:8b"); the product names are fixed by the owner.
_PRODUCT_NAMES = (("qwen3-8b", "Qwen3:8B"), ("qwen3-1-7b", "Qwen3-1.7B"), ("qwen3-1.7b", "Qwen3-1.7B"))


def product_name(f: OptionFacts) -> str:
    key = (f.model_key or "").lower()
    for prefix, name in _PRODUCT_NAMES:
        if key == prefix or key.startswith(prefix + "-") or key.startswith(prefix + "_"):
            return name
    return f.display_name


def product_name_for_key(model_key: str, fallback: str) -> str:
    key = (model_key or "").lower()
    for prefix, name in _PRODUCT_NAMES:
        if key == prefix or key.startswith(prefix + "-") or key.startswith(prefix + "_"):
            return name
    return fallback


def build_options(facts: list[OptionFacts], audience: Audience, *, include_unavailable: bool = False) -> list[Option]:
    """The options a user may CHOOSE, deterministic order (recommended default first, then by display name / id).

    Master 4.2 (decision M-D1): options that are not eligible (candidate that failed, training output, unapproved, revoked, wrong task or audience, unverifiable digest, ...) are NOT returned
    and therefore never displayed. They are still refused by `resolve_option` with a precise error if a client names one anyway. `include_unavailable=True` is for operators/tests only.
    `recommended` is computed here from server facts (baseline AND default AND eligible); a client must never infer it."""
    out: list[Option] = []
    for f in facts:
        why = _reason(f, audience)
        selectable = why is None
        if not selectable and not include_unavailable:
            continue
        badge = _badge(f, selectable)
        name = product_name(f)
        label = f"{name} ({badge})" if badge else name
        out.append(Option(f.option_id, name, badge, label, selectable, None if selectable else why[1], recommended=selectable and f.is_baseline and f.is_default))
    by_id = {f.option_id: f for f in facts}
    out.sort(key=lambda o: (not by_id[o.option_id].is_default, o.display_name, o.option_id))
    return out


def assert_servable(f: OptionFacts, audience: Audience) -> OptionFacts:
    """Defence in depth for components (e.g. the provider factory) that receive facts: re-applies the same server-side rules."""
    why = _reason(f, audience)
    if why is not None:
        raise SelectionError(why[0], why[1])
    return f


def check_defaults(facts: list[OptionFacts]) -> None:
    """At most one ACTIVE binding may be the default for a task; two is an operator error and is refused, never guessed."""
    if len([f for f in facts if f.is_default and f.binding_active]) > 1:
        raise SelectionError("ambiguous_default", "Có nhiều hơn một mô hình mặc định.")


def resolve_option(option_id: str | None, facts: list[OptionFacts], audience: Audience) -> OptionFacts:
    """Returns the facts of the option that may serve this request, or raises SelectionError. `option_id=None` selects the
    server default (the ACTIVE baseline binding). No silent substitution: an invalid explicit choice is an error."""
    check_defaults(facts)
    by_id = {f.option_id: f for f in facts}
    if option_id is None:
        defaults = [f for f in facts if f.is_default and _reason(f, audience) is None]
        if len(defaults) != 1:
            raise SelectionError("no_default_model", "Chưa có mô hình mặc định khả dụng.")
        return defaults[0]
    if not isinstance(option_id, str) or option_id not in by_id:
        raise SelectionError("unknown_model", "Mô hình không tồn tại.")
    f = by_id[option_id]
    why = _reason(f, audience)
    if why is not None:
        raise SelectionError(why[0], why[1])
    return f
