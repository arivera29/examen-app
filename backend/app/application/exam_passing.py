"""Nota de aprobación del examen.

Se configura en puntos (misma escala que ``Exam.total_score``). Si un examen no la
tiene (exámenes anteriores a esta configuración), se usa el 60 % del puntaje total.
"""

from typing import Optional

from app.domain.entities import Exam

DEFAULT_PASSING_RATIO = 0.6


class InvalidPassingScoreError(ValueError):
    pass


def default_passing_score(total_score: float) -> float:
    return round(float(total_score) * DEFAULT_PASSING_RATIO, 2)


def resolve_passing_score(value: Optional[float], total_score: float) -> float:
    """Valida la nota de aprobación enviada; si no se envía, usa la predeterminada."""
    if value is None:
        return default_passing_score(total_score)
    score = round(float(value), 2)
    if score <= 0 or score > float(total_score):
        raise InvalidPassingScoreError(
            "La nota de aprobación debe ser mayor que 0 y no superar el puntaje total del examen"
        )
    return score


def get_passing_score(exam: Exam) -> float:
    if exam.passing_score is None:
        return default_passing_score(exam.total_score)
    return float(exam.passing_score)


def get_passing_percentage(exam: Exam) -> float:
    if not exam.total_score:
        return DEFAULT_PASSING_RATIO * 100
    return round(get_passing_score(exam) / float(exam.total_score) * 100, 2)
