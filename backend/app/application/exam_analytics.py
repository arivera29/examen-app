"""Estadísticas grupales de un examen para el dashboard del docente.

Población analizada: el intento final (el último finalizado) de cada invitado,
igual que el informe de calificaciones. Los intentos en curso solo cuentan para
participación.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from statistics import median, pstdev
from typing import Optional
from uuid import UUID

from app.application.attempt_access import is_finished_attempt
from app.application.attempt_fraud import compute_attempt_fraud_score, resolve_final_attempt
from app.application.attempt_questions import resolve_attempt_question_configs
from app.application.attempt_scoring import compute_attempt_score
from app.application.exam_passing import get_passing_percentage, get_passing_score
from app.domain.entities import (
    Answer,
    Exam,
    ExamAttempt,
    ExamInvitation,
    ProctoringEvent,
    Question,
)
from app.domain.enums import AttemptStatus, QuestionType

NO_TOPIC_LABEL = "Sin temática"
SCORE_BUCKET_SIZE = 10
# Proporción de participantes en los grupos alto/bajo del índice de discriminación.
DISCRIMINATION_GROUP_RATIO = 0.27
MIN_PARTICIPANTS_FOR_DISCRIMINATION = 4
# Umbrales de riesgo de fraude (coinciden con el informe: > 50 % es alto).
FRAUD_MEDIUM_THRESHOLD = 0.2
FRAUD_HIGH_THRESHOLD = 0.5

ANSWER_CORRECT = "correct"
ANSWER_INCORRECT = "incorrect"
ANSWER_UNANSWERED = "unanswered"
ANSWER_PENDING = "pending"


@dataclass
class _QuestionOutcome:
    question_id: UUID
    points: float
    state: str
    selected_option_ids: list[UUID] = field(default_factory=list)


@dataclass
class _Participant:
    attempt: ExamAttempt
    invitation: Optional[ExamInvitation]
    score: float
    percentage: float
    duration_seconds: Optional[int]
    fraud_score: float
    outcomes: list[_QuestionOutcome]

    def count(self, state: str) -> int:
        return sum(1 for outcome in self.outcomes if outcome.state == state)


def _answer_state(answer: Optional[Answer]) -> str:
    if answer is None:
        return ANSWER_UNANSWERED
    has_response = bool(
        answer.selected_option_ids or (answer.open_text and answer.open_text.strip())
    )
    if answer.is_correct is True:
        return ANSWER_CORRECT
    if answer.is_correct is False:
        return ANSWER_INCORRECT if has_response else ANSWER_UNANSWERED
    # Respondida pero sin calificar (p. ej. pregunta abierta).
    return ANSWER_PENDING if has_response else ANSWER_UNANSWERED


def _duration_seconds(attempt: ExamAttempt) -> Optional[int]:
    if not attempt.started_at or not attempt.submitted_at:
        return None
    started = attempt.started_at
    submitted = attempt.submitted_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    if submitted.tzinfo is None:
        submitted = submitted.replace(tzinfo=timezone.utc)
    seconds = int((submitted - started).total_seconds())
    return seconds if seconds >= 0 else None


def _rate(part: int | float, whole: int | float) -> float:
    return round(part / whole * 100, 1) if whole else 0.0


def _round(value: Optional[float], digits: int = 1) -> Optional[float]:
    return round(value, digits) if value is not None else None


def _build_participant(
    exam: Exam,
    attempt: ExamAttempt,
    invitation: Optional[ExamInvitation],
    answers: list[Answer],
    events: list[ProctoringEvent],
) -> _Participant:
    answers_by_question = {answer.question_id: answer for answer in answers}
    outcomes: list[_QuestionOutcome] = []
    seen: set[UUID] = set()
    for config in resolve_attempt_question_configs(exam, attempt):
        if config.question_id in seen:
            continue
        seen.add(config.question_id)
        answer = answers_by_question.get(config.question_id)
        outcomes.append(
            _QuestionOutcome(
                question_id=config.question_id,
                points=float(config.points),
                state=_answer_state(answer),
                selected_option_ids=list(answer.selected_option_ids) if answer else [],
            )
        )

    recomputed = compute_attempt_score(exam, attempt, answers)
    has_graded = any(answer.is_correct is True for answer in answers)
    score = recomputed if has_graded or attempt.score is None else float(attempt.score)
    percentage = score / exam.total_score * 100 if exam.total_score else 0.0
    return _Participant(
        attempt=attempt,
        invitation=invitation,
        score=round(score, 2),
        percentage=round(percentage, 1),
        duration_seconds=_duration_seconds(attempt),
        fraud_score=compute_attempt_fraud_score(attempt, events, exam.proctoring_sensitivity),
        outcomes=outcomes,
    )


def _score_distribution(participants: list[_Participant]) -> list[dict]:
    buckets = []
    for start in range(0, 100, SCORE_BUCKET_SIZE):
        end = start + SCORE_BUCKET_SIZE
        buckets.append({"label": f"{start}–{end}", "min": start, "max": end, "count": 0})
    for participant in participants:
        pct = min(max(participant.percentage, 0.0), 100.0)
        index = min(int(pct // SCORE_BUCKET_SIZE), len(buckets) - 1)
        buckets[index]["count"] += 1
    return buckets


def _ranking(participants: list[_Participant], passing_score: float) -> list[dict]:
    ordered = sorted(
        participants,
        key=lambda p: (
            -p.score,
            p.duration_seconds if p.duration_seconds is not None else math.inf,
            (p.attempt.invitee_full_name or "").lower(),
        ),
    )
    rows = []
    position = 0
    previous_score: Optional[float] = None
    for index, participant in enumerate(ordered, start=1):
        # Ranking de competición: empates en nota comparten posición (1, 1, 3).
        if previous_score is None or participant.score != previous_score:
            position = index
        previous_score = participant.score
        rows.append(
            {
                "position": position,
                "attempt_id": str(participant.attempt.id),
                "attempt_number": participant.attempt.attempt_number,
                "invitee_full_name": participant.attempt.invitee_full_name,
                "invitee_email": participant.invitation.invitee_email if participant.invitation else "",
                "score": participant.score,
                "percentage": participant.percentage,
                "passed": participant.score >= passing_score,
                "correct": participant.count(ANSWER_CORRECT),
                "incorrect": participant.count(ANSWER_INCORRECT),
                "unanswered": participant.count(ANSWER_UNANSWERED),
                "pending": participant.count(ANSWER_PENDING),
                "duration_seconds": participant.duration_seconds,
                "fraud_score": round(participant.fraud_score, 2),
                "status": participant.attempt.status.value,
            }
        )
    return rows


def _discrimination_groups(
    participants: list[_Participant],
) -> tuple[list[_Participant], list[_Participant]]:
    if len(participants) < MIN_PARTICIPANTS_FOR_DISCRIMINATION:
        return [], []
    ordered = sorted(participants, key=lambda p: p.percentage, reverse=True)
    size = max(1, round(len(ordered) * DISCRIMINATION_GROUP_RATIO))
    return ordered[:size], ordered[-size:]


def _group_correct_rate(group: list[_Participant], question_id: UUID) -> Optional[float]:
    presented = [
        outcome
        for participant in group
        for outcome in participant.outcomes
        if outcome.question_id == question_id
    ]
    if not presented:
        return None
    return sum(1 for outcome in presented if outcome.state == ANSWER_CORRECT) / len(presented)


def _question_stats(
    participants: list[_Participant],
    questions_by_id: dict[UUID, Question],
) -> list[dict]:
    upper, lower = _discrimination_groups(participants)
    aggregated: dict[UUID, dict] = {}
    option_counts: dict[UUID, dict[UUID, int]] = {}
    for participant in participants:
        for outcome in participant.outcomes:
            row = aggregated.setdefault(
                outcome.question_id,
                {
                    "presented": 0,
                    ANSWER_CORRECT: 0,
                    ANSWER_INCORRECT: 0,
                    ANSWER_UNANSWERED: 0,
                    ANSWER_PENDING: 0,
                    "points_possible": 0.0,
                    "points_earned": 0.0,
                },
            )
            row["presented"] += 1
            row[outcome.state] += 1
            row["points_possible"] += outcome.points
            if outcome.state == ANSWER_CORRECT:
                row["points_earned"] += outcome.points
            counts = option_counts.setdefault(outcome.question_id, {})
            for option_id in outcome.selected_option_ids:
                counts[option_id] = counts.get(option_id, 0) + 1

    stats = []
    for question_id, row in aggregated.items():
        question = questions_by_id.get(question_id)
        graded = row[ANSWER_CORRECT] + row[ANSWER_INCORRECT] + row[ANSWER_UNANSWERED]
        discrimination = None
        if upper and lower:
            upper_rate = _group_correct_rate(upper, question_id)
            lower_rate = _group_correct_rate(lower, question_id)
            if upper_rate is not None and lower_rate is not None:
                discrimination = round(upper_rate - lower_rate, 2)
        options = []
        if question and question.question_type != QuestionType.OPEN:
            counts = option_counts.get(question_id, {})
            options = [
                {
                    "option_id": str(option.id),
                    "text": option.text,
                    "is_correct": option.is_correct,
                    "count": counts.get(option.id, 0),
                }
                for option in sorted(question.options, key=lambda o: o.order)
            ]
        stats.append(
            {
                "question_id": str(question_id),
                "text": question.text if question else "(pregunta eliminada)",
                "question_type": question.question_type.value if question else None,
                "topic_name": (question.topic_name if question else None) or NO_TOPIC_LABEL,
                "presented": row["presented"],
                "correct": row[ANSWER_CORRECT],
                "incorrect": row[ANSWER_INCORRECT],
                "unanswered": row[ANSWER_UNANSWERED],
                "pending": row[ANSWER_PENDING],
                # Las respuestas sin calificar no cuentan para la tasa de acierto.
                "correct_rate": _rate(row[ANSWER_CORRECT], graded),
                "discrimination": discrimination,
                "options": options,
            }
        )
    stats.sort(key=lambda item: (item["correct_rate"], -item["presented"]))
    return stats


def _topic_stats(
    participants: list[_Participant],
    questions_by_id: dict[UUID, Question],
) -> list[dict]:
    topics: dict[str, dict] = {}
    for participant in participants:
        for outcome in participant.outcomes:
            question = questions_by_id.get(outcome.question_id)
            topic_key = str(question.topic_id) if question and question.topic_id else ""
            topic_name = (question.topic_name if question else None) or NO_TOPIC_LABEL
            row = topics.setdefault(
                topic_key,
                {
                    "topic_id": topic_key or None,
                    "topic_name": topic_name,
                    "question_ids": set(),
                    "presented": 0,
                    ANSWER_CORRECT: 0,
                    ANSWER_INCORRECT: 0,
                    ANSWER_UNANSWERED: 0,
                    ANSWER_PENDING: 0,
                    "points_possible": 0.0,
                    "points_earned": 0.0,
                },
            )
            row["question_ids"].add(outcome.question_id)
            row["presented"] += 1
            row[outcome.state] += 1
            row["points_possible"] += outcome.points
            if outcome.state == ANSWER_CORRECT:
                row["points_earned"] += outcome.points

    result = []
    for row in topics.values():
        graded = row[ANSWER_CORRECT] + row[ANSWER_INCORRECT] + row[ANSWER_UNANSWERED]
        result.append(
            {
                "topic_id": row["topic_id"],
                "topic_name": row["topic_name"],
                "question_count": len(row["question_ids"]),
                "presented": row["presented"],
                "correct": row[ANSWER_CORRECT],
                "incorrect": row[ANSWER_INCORRECT],
                "unanswered": row[ANSWER_UNANSWERED],
                "pending": row[ANSWER_PENDING],
                "correct_rate": _rate(row[ANSWER_CORRECT], graded),
                "points_earned": round(row["points_earned"], 2),
                "points_possible": round(row["points_possible"], 2),
                # Calificación de la temática: % de los puntos posibles obtenidos.
                "score_rate": _rate(row["points_earned"], row["points_possible"]),
            }
        )
    result.sort(key=lambda item: (item["score_rate"], item["topic_name"].lower()))
    return result


def _integrity(participants: list[_Participant], events_count: int) -> dict:
    low = medium = high = 0
    for participant in participants:
        if participant.fraud_score > FRAUD_HIGH_THRESHOLD:
            high += 1
        elif participant.fraud_score >= FRAUD_MEDIUM_THRESHOLD:
            medium += 1
        else:
            low += 1
    return {
        "low": low,
        "medium": medium,
        "high": high,
        "events_total": events_count,
        "medium_threshold": FRAUD_MEDIUM_THRESHOLD,
        "high_threshold": FRAUD_HIGH_THRESHOLD,
    }


def build_exam_analytics(
    exam: Exam,
    invitations: list[ExamInvitation],
    attempts: list[ExamAttempt],
    answers_by_attempt: dict[UUID, list[Answer]],
    events_by_attempt: dict[UUID, list[ProctoringEvent]],
    questions_by_id: dict[UUID, Question],
) -> dict:
    # La aprobación se define en la configuración del examen (nota en puntos).
    passing_score = get_passing_score(exam)
    pass_percentage = get_passing_percentage(exam)
    invitations_by_id = {invitation.id: invitation for invitation in invitations}
    invitee_emails = {invitation.invitee_email.lower() for invitation in invitations}

    attempts_by_email: dict[str, list[ExamAttempt]] = {}
    for attempt in attempts:
        invitation = invitations_by_id.get(attempt.invitation_id)
        if not invitation:
            continue
        attempts_by_email.setdefault(invitation.invitee_email.lower(), []).append(attempt)

    participants: list[_Participant] = []
    in_progress = 0
    events_total = 0
    for email_attempts in attempts_by_email.values():
        final_attempt = resolve_final_attempt(
            [attempt for attempt in email_attempts if is_finished_attempt(attempt)]
        )
        if any(attempt.status == AttemptStatus.IN_PROGRESS for attempt in email_attempts):
            in_progress += 1
        if not final_attempt:
            continue
        events = events_by_attempt.get(final_attempt.id, [])
        events_total += len(events)
        participants.append(
            _build_participant(
                exam,
                final_attempt,
                invitations_by_id.get(final_attempt.invitation_id),
                answers_by_attempt.get(final_attempt.id, []),
                events,
            )
        )

    percentages = [participant.percentage for participant in participants]
    durations = [p.duration_seconds for p in participants if p.duration_seconds is not None]
    passed = sum(1 for participant in participants if participant.score >= passing_score)
    invited = len(invitee_emails)
    started = len(attempts_by_email)

    breakdown = {
        state: sum(participant.count(state) for participant in participants)
        for state in (ANSWER_CORRECT, ANSWER_INCORRECT, ANSWER_UNANSWERED, ANSWER_PENDING)
    }

    return {
        "exam_id": str(exam.id),
        "exam_title": exam.title,
        "total_score": exam.total_score,
        "question_count": exam.question_count,
        "passing_score": passing_score,
        "pass_percentage": pass_percentage,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "invited": invited,
            "started": started,
            "finished": len(participants),
            "in_progress": in_progress,
            "not_started": max(invited - started, 0),
            "participation_rate": _rate(len(participants), invited),
            "average_score": _round(
                sum(p.score for p in participants) / len(participants) if participants else None, 2
            ),
            "average_percentage": _round(sum(percentages) / len(percentages) if percentages else None),
            "median_percentage": _round(median(percentages) if percentages else None),
            "std_dev_percentage": _round(pstdev(percentages) if len(percentages) > 1 else None),
            "highest_percentage": _round(max(percentages) if percentages else None),
            "lowest_percentage": _round(min(percentages) if percentages else None),
            "pass_count": passed,
            "fail_count": len(participants) - passed,
            "pass_rate": _rate(passed, len(participants)),
            "average_duration_seconds": round(sum(durations) / len(durations)) if durations else None,
        },
        "answer_breakdown": breakdown,
        "score_distribution": _score_distribution(participants),
        "topics": _topic_stats(participants, questions_by_id),
        "questions": _question_stats(participants, questions_by_id),
        "ranking": _ranking(participants, passing_score),
        "integrity": _integrity(participants, events_total),
    }
