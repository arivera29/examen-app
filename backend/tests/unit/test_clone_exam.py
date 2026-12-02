"""Clonar la configuración de un examen (sin invitaciones)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.application.use_cases import (
    CloneExamUseCase,
    NotFoundError,
    build_clone_title,
    resolve_clone_schedule,
)
from app.domain.entities import Exam, ExamBankConfig, ExamQuestionConfig
from app.domain.enums import AttemptPolicy, ExamMode, ExamStatus


def _source_exam(owner_id, *, starts_at=None, closes_at=None) -> Exam:
    now = datetime.now(timezone.utc)
    bank_id = uuid4()
    question_id = uuid4()
    return Exam(
        title="Parcial 1",
        description="Unidad 1",
        owner_id=owner_id,
        question_bank_id=bank_id,
        mode=ExamMode.REAL,
        total_score=50,
        question_count=1,
        starts_at=starts_at or now - timedelta(days=1),
        closes_at=closes_at or now + timedelta(days=3),
        random_selection=False,
        enforce_question_time=False,
        duration_minutes=45,
        require_camera=False,
        require_attempt_video=False,
        max_attempts=3,
        attempt_policy=AttemptPolicy.SEQUENTIAL,
        proctoring_sensitivity=0.7,
        attempt_cooldown_enabled=True,
        attempt_cooldown_seconds=120,
        status=ExamStatus.PUBLISHED,
        selected_question_ids=[question_id],
        question_configs=[
            ExamQuestionConfig(question_id=question_id, order=0, points=50, time_seconds=60)
        ],
        bank_configs=[ExamBankConfig(question_bank_id=bank_id, question_count=1)],
    )


def _use_case(source: Exam):
    exam_repo = MagicMock()
    exam_repo.get_by_id.return_value = source
    exam_repo.create.side_effect = lambda exam: exam
    return CloneExamUseCase(exam_repo), exam_repo


class TestCloneExamUseCase:
    def test_copies_configuration_into_new_draft_exam(self):
        owner_id = uuid4()
        source = _source_exam(owner_id)
        use_case, exam_repo = _use_case(source)

        clone = use_case.execute(owner_id, source.id)

        exam_repo.create.assert_called_once()
        assert clone.id != source.id
        assert clone.title == "Copia de Parcial 1"
        assert clone.status == ExamStatus.DRAFT
        for field in (
            "description",
            "question_bank_id",
            "mode",
            "total_score",
            "question_count",
            "starts_at",
            "closes_at",
            "random_selection",
            "enforce_question_time",
            "duration_minutes",
            "require_camera",
            "require_attempt_video",
            "max_attempts",
            "attempt_policy",
            "proctoring_sensitivity",
            "attempt_cooldown_enabled",
            "attempt_cooldown_seconds",
            "selected_question_ids",
            "question_configs",
            "bank_configs",
        ):
            assert getattr(clone, field) == getattr(source, field), field

    def test_clone_does_not_share_mutable_lists(self):
        owner_id = uuid4()
        source = _source_exam(owner_id)
        use_case, _ = _use_case(source)

        clone = use_case.execute(owner_id, source.id)

        assert clone.selected_question_ids is not source.selected_question_ids
        assert clone.question_configs[0] is not source.question_configs[0]
        assert clone.bank_configs[0] is not source.bank_configs[0]

    def test_does_not_touch_invitations(self):
        owner_id = uuid4()
        source = _source_exam(owner_id)
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = source
        exam_repo.create.side_effect = lambda exam: exam

        # El caso de uso no recibe repositorio de invitaciones: no puede copiarlas.
        CloneExamUseCase(exam_repo).execute(owner_id, source.id)

        assert [call[0] for call in exam_repo.method_calls] == ["get_by_id", "create"]

    def test_rejects_exam_from_other_owner(self):
        source = _source_exam(uuid4())
        use_case, exam_repo = _use_case(source)

        with pytest.raises(NotFoundError):
            use_case.execute(uuid4(), source.id)
        exam_repo.create.assert_not_called()

    def test_closed_exam_gets_new_window_from_now(self):
        owner_id = uuid4()
        now = datetime.now(timezone.utc)
        source = _source_exam(
            owner_id,
            starts_at=now - timedelta(days=10),
            closes_at=now - timedelta(days=8),
        )
        use_case, _ = _use_case(source)

        clone = use_case.execute(owner_id, source.id)

        assert clone.closes_at > now
        assert clone.closes_at - clone.starts_at == timedelta(days=2)


class TestCloneHelpers:
    def test_title_is_truncated(self):
        assert len(build_clone_title("x" * 300)) == 255

    def test_keeps_future_schedule(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        starts = now + timedelta(days=1)
        closes = now + timedelta(days=2)
        assert resolve_clone_schedule(starts, closes, now) == (starts, closes)
