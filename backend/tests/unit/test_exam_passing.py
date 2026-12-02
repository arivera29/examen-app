"""Nota de aprobación configurada en el examen."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.application.exam_passing import (
    InvalidPassingScoreError,
    get_passing_percentage,
    get_passing_score,
    resolve_passing_score,
)
from app.application.use_cases import (
    CloneExamUseCase,
    CreateExamUseCase,
    UpdateExamUseCase,
    ValidationError,
)
from app.domain.entities import Exam, ExamAttempt, Question, QuestionBank, QuestionOption
from app.domain.enums import AttemptStatus, ExamMode, QuestionType

FUTURE_CLOSES_AT = datetime.now(timezone.utc) + timedelta(days=7)


def _exam(owner_id, total_score=100, passing_score=None) -> Exam:
    return Exam(
        title="Parcial",
        description="",
        owner_id=owner_id,
        question_bank_id=uuid4(),
        mode=ExamMode.REAL,
        total_score=total_score,
        question_count=3,
        closes_at=FUTURE_CLOSES_AT,
        random_selection=True,
        passing_score=passing_score,
    )


def _create_use_case(owner_id):
    bank_id = uuid4()
    bank = QuestionBank(name="Bank", description="", owner_id=owner_id, id=bank_id)
    questions = [
        Question(
            text=f"Q{i}",
            question_type=QuestionType.SINGLE_CHOICE,
            time_seconds=60,
            owner_id=owner_id,
            options=[QuestionOption(text="A", is_correct=True)],
        )
        for i in range(5)
    ]
    exam_repo = MagicMock()
    exam_repo.create.side_effect = lambda e: e
    exam_repo.update.side_effect = lambda e: e
    bank_repo = MagicMock()
    bank_repo.get_by_id.return_value = bank
    question_repo = MagicMock()
    question_repo.list_by_bank.return_value = questions
    return exam_repo, bank_repo, question_repo, bank_id


def _exam_data(bank_id, **overrides) -> dict:
    data = {
        "title": "Parcial",
        "question_bank_id": bank_id,
        "mode": ExamMode.REAL,
        "total_score": 5,
        "question_count": 3,
        "closes_at": FUTURE_CLOSES_AT,
        "random_selection": True,
    }
    data.update(overrides)
    return data


class TestPassingHelpers:
    def test_default_is_60_percent(self):
        assert resolve_passing_score(None, 5) == 3.0
        assert get_passing_score(_exam(uuid4(), total_score=50)) == 30.0

    def test_percentage(self):
        assert get_passing_percentage(_exam(uuid4(), total_score=5, passing_score=3.5)) == 70.0

    @pytest.mark.parametrize("value", [0, -1, 5.01])
    def test_rejects_out_of_range(self, value):
        with pytest.raises(InvalidPassingScoreError):
            resolve_passing_score(value, 5)

    def test_accepts_total_score(self):
        assert resolve_passing_score(5, 5) == 5.0


class TestCreateExamPassingScore:
    def test_stores_configured_passing_score(self):
        owner_id = uuid4()
        exam_repo, bank_repo, question_repo, bank_id = _create_use_case(owner_id)
        exam = CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
            owner_id, _exam_data(bank_id, passing_score=3.5)
        )
        assert exam.passing_score == 3.5

    def test_defaults_when_missing(self):
        owner_id = uuid4()
        exam_repo, bank_repo, question_repo, bank_id = _create_use_case(owner_id)
        exam = CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
            owner_id, _exam_data(bank_id)
        )
        assert exam.passing_score == 3.0

    def test_rejects_passing_score_above_total(self):
        owner_id = uuid4()
        exam_repo, bank_repo, question_repo, bank_id = _create_use_case(owner_id)
        with pytest.raises(ValidationError, match="nota de aprobación"):
            CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
                owner_id, _exam_data(bank_id, passing_score=6)
            )


class TestUpdateExamPassingScore:
    def test_can_change_passing_score_with_attempts(self):
        owner_id = uuid4()
        exam = _exam(owner_id, total_score=100, passing_score=60)
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = exam
        exam_repo.update.side_effect = lambda e: e
        attempt_repo = MagicMock()
        attempt_repo.list_by_exam.return_value = [
            ExamAttempt(invitation_id=uuid4(), exam_id=exam.id, status=AttemptStatus.SUBMITTED)
        ]

        updated = UpdateExamUseCase(exam_repo, MagicMock(), MagicMock(), attempt_repo).execute(
            owner_id,
            exam.id,
            {"title": "Parcial", "description": "", "passing_score": 70, "total_score": 999},
        )

        assert updated.passing_score == 70
        assert updated.total_score == 100  # el resto de la configuración sigue bloqueada

    def test_validates_against_current_total_with_attempts(self):
        owner_id = uuid4()
        exam = _exam(owner_id, total_score=100, passing_score=60)
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = exam
        attempt_repo = MagicMock()
        attempt_repo.list_by_exam.return_value = [
            ExamAttempt(invitation_id=uuid4(), exam_id=exam.id, status=AttemptStatus.SUBMITTED)
        ]
        with pytest.raises(ValidationError):
            UpdateExamUseCase(exam_repo, MagicMock(), MagicMock(), attempt_repo).execute(
                owner_id, exam.id, {"title": "Parcial", "passing_score": 150}
            )

    def test_full_update_sets_passing_score(self):
        owner_id = uuid4()
        exam_repo, bank_repo, question_repo, bank_id = _create_use_case(owner_id)
        exam = _exam(owner_id, total_score=100, passing_score=60)
        exam_repo.get_by_id.return_value = exam
        attempt_repo = MagicMock()
        attempt_repo.list_by_exam.return_value = []

        updated = UpdateExamUseCase(exam_repo, bank_repo, question_repo, attempt_repo).execute(
            owner_id, exam.id, _exam_data(bank_id, total_score=5, passing_score=3)
        )

        assert updated.total_score == 5
        assert updated.passing_score == 3


class TestClonePassingScore:
    def test_clone_keeps_passing_score(self):
        owner_id = uuid4()
        source = _exam(owner_id, passing_score=75)
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = source
        exam_repo.create.side_effect = lambda e: e
        clone = CloneExamUseCase(exam_repo).execute(owner_id, source.id)
        assert clone.passing_score == 75
