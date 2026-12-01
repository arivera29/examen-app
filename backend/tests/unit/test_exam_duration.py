from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.application.exam_timing import (
    get_remaining_seconds,
    get_total_exam_seconds,
    is_exam_time_expired,
)
from app.application.attempt_scoring import compute_attempt_score
from app.application.use_cases import (
    CreateExamUseCase,
    FinalizeExpiredAttemptsUseCase,
    ValidationError,
)
from app.domain.entities import (
    Answer,
    Exam,
    ExamAttempt,
    ExamQuestionConfig,
    Question,
    QuestionBank,
    QuestionOption,
)
from app.domain.enums import AttemptStatus, ExamMode, QuestionType

NOW = datetime.now(timezone.utc)
FUTURE_CLOSES_AT = NOW + timedelta(days=7)


def _exam(duration_minutes=None, enforce_question_time=False) -> Exam:
    return Exam(
        title="Exam",
        description="",
        owner_id=uuid4(),
        question_bank_id=uuid4(),
        mode=ExamMode.REAL,
        total_score=10,
        question_count=2,
        closes_at=FUTURE_CLOSES_AT,
        random_selection=True,
        enforce_question_time=enforce_question_time,
        duration_minutes=duration_minutes,
        id=uuid4(),
    )


def _attempt(exam: Exam, started_minutes_ago: float, status=AttemptStatus.IN_PROGRESS) -> ExamAttempt:
    q1, q2 = uuid4(), uuid4()
    return ExamAttempt(
        invitation_id=uuid4(),
        exam_id=exam.id,
        status=status,
        started_at=NOW - timedelta(minutes=started_minutes_ago),
        selected_question_ids=[q1, q2],
        question_configs=[
            ExamQuestionConfig(question_id=q1, order=0, points=5, time_seconds=60),
            ExamQuestionConfig(question_id=q2, order=1, points=5, time_seconds=60),
        ],
    )


class TestDurationTiming:
    def test_duration_overrides_question_times(self):
        exam = _exam(duration_minutes=45)
        attempt = _attempt(exam, started_minutes_ago=0)
        assert get_total_exam_seconds(exam, attempt) == 45 * 60

    def test_without_duration_uses_question_times(self):
        exam = _exam(duration_minutes=None)
        attempt = _attempt(exam, started_minutes_ago=0)
        assert get_total_exam_seconds(exam, attempt) == 120

    def test_duration_ignored_when_enforcing_question_time(self):
        exam = _exam(duration_minutes=45, enforce_question_time=True)
        attempt = _attempt(exam, started_minutes_ago=0)
        assert get_total_exam_seconds(exam, attempt) == 120

    def test_remaining_counts_from_attempt_start(self):
        exam = _exam(duration_minutes=30)
        attempt = _attempt(exam, started_minutes_ago=10)
        remaining = get_remaining_seconds(exam, attempt, now=NOW)
        assert remaining == 20 * 60

    def test_expired_after_duration(self):
        exam = _exam(duration_minutes=30)
        assert is_exam_time_expired(exam, _attempt(exam, started_minutes_ago=31), now=NOW)
        assert not is_exam_time_expired(exam, _attempt(exam, started_minutes_ago=29), now=NOW)

    def test_grace_allows_answer_right_after_deadline(self):
        exam = _exam(duration_minutes=30)
        attempt = _attempt(exam, started_minutes_ago=30 + 2 / 60)  # 2 s tarde
        assert is_exam_time_expired(exam, attempt, now=NOW)
        assert not is_exam_time_expired(exam, attempt, grace_seconds=5, now=NOW)


class TestFinalizeExpiredAttempts:
    def test_submits_only_expired_attempts(self):
        exam = _exam(duration_minutes=30)
        expired = _attempt(exam, started_minutes_ago=40)
        active = _attempt(exam, started_minutes_ago=5)
        timed_out = _attempt(exam, started_minutes_ago=1, status=AttemptStatus.TIMED_OUT)
        submitted = _attempt(exam, started_minutes_ago=40, status=AttemptStatus.SUBMITTED)
        submit = MagicMock()
        submit.execute.side_effect = lambda attempt_id, skip_video_required: attempt_id

        result = FinalizeExpiredAttemptsUseCase(MagicMock(), submit).execute(
            exam, [expired, active, timed_out, submitted]
        )

        assert set(result) == {expired.id, timed_out.id}
        for call in submit.execute.call_args_list:
            assert call.kwargs["skip_video_required"] is True

    def test_unanswered_questions_score_zero(self):
        exam = _exam(duration_minutes=30)
        attempt = _attempt(exam, started_minutes_ago=40)
        answered = Answer(
            attempt_id=attempt.id,
            question_id=attempt.selected_question_ids[0],
            is_correct=True,
            points_earned=5,
        )
        # Solo una de dos preguntas respondida: 5 de 10 puntos.
        assert compute_attempt_score(exam, attempt, [answered]) == 5


class TestCreateExamDuration:
    def _create(self, **overrides):
        owner_id = uuid4()
        bank_id = uuid4()
        bank_repo = MagicMock()
        bank_repo.get_by_id.return_value = QuestionBank(
            name="Banco", description="", owner_id=owner_id, id=bank_id
        )
        question_repo = MagicMock()
        question_repo.list_by_bank.return_value = [
            Question(
                text=f"Q{i}",
                question_type=QuestionType.SINGLE_CHOICE,
                time_seconds=60,
                owner_id=owner_id,
                options=[QuestionOption(text="A", is_correct=True)],
            )
            for i in range(3)
        ]
        exam_repo = MagicMock()
        exam_repo.create.side_effect = lambda e: e
        data = {
            "title": "Examen",
            "question_bank_id": bank_id,
            "question_count": 2,
            "mode": ExamMode.REAL,
            "total_score": 10,
            "closes_at": FUTURE_CLOSES_AT,
            "random_selection": True,
            **overrides,
        }
        return CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(owner_id, data)

    def test_stores_duration_without_question_time(self):
        assert self._create(duration_minutes=60).duration_minutes == 60

    def test_discards_duration_with_question_time(self):
        exam = self._create(duration_minutes=60, enforce_question_time=True)
        assert exam.duration_minutes is None

    def test_duration_is_optional(self):
        assert self._create().duration_minutes is None

    def test_rejects_zero_duration(self):
        with pytest.raises(ValidationError):
            self._create(duration_minutes=0)
