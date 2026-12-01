"""Cámara obligatoria por invitado aunque el examen no la tenga habilitada."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.application.camera_policy import attempt_uses_camera, invitation_requires_camera
from app.application.use_cases import (
    InviteToExamUseCase,
    SaveAttemptSnapshotUseCase,
    StartExamAttemptUseCase,
    UpdateInvitationCameraUseCase,
    ValidationError,
)
from app.domain.entities import (
    Exam,
    ExamAttempt,
    ExamInvitation,
    Question,
    QuestionOption,
)
from app.domain.enums import AttemptStatus, ExamMode, QuestionType, SnapshotType

FUTURE_CLOSES_AT = datetime.now(timezone.utc) + timedelta(days=7)


def _exam(require_camera: bool, owner_id=None) -> Exam:
    return Exam(
        title="Exam",
        description="",
        owner_id=owner_id or uuid4(),
        question_bank_id=uuid4(),
        mode=ExamMode.REAL,
        total_score=100,
        question_count=1,
        closes_at=FUTURE_CLOSES_AT,
        random_selection=True,
        max_attempts=1,
        require_camera=require_camera,
    )


def _question_repo() -> MagicMock:
    repo = MagicMock()
    repo.list_by_bank.return_value = [
        Question(
            text="Q1",
            question_type=QuestionType.SINGLE_CHOICE,
            time_seconds=60,
            owner_id=uuid4(),
            options=[QuestionOption(text="A", is_correct=True)],
        )
    ]
    return repo


def _start_use_case(exam: Exam, invitation: ExamInvitation) -> StartExamAttemptUseCase:
    invitation_repo = MagicMock()
    invitation_repo.get_by_token.return_value = invitation
    invitation_repo.update.side_effect = lambda inv: inv
    attempt_repo = MagicMock()
    attempt_repo.list_by_email.return_value = []
    attempt_repo.create.side_effect = lambda attempt: attempt
    exam_repo = MagicMock()
    exam_repo.get_by_id.return_value = exam
    return StartExamAttemptUseCase(invitation_repo, attempt_repo, exam_repo, _question_repo())


class TestCameraPolicy:
    def test_exam_camera_applies_to_everyone(self):
        exam = _exam(require_camera=True)
        invitation = ExamInvitation(exam_id=exam.id, invitee_email="a@test.com")
        assert invitation_requires_camera(exam, invitation) is True

    def test_invitation_override_when_exam_without_camera(self):
        exam = _exam(require_camera=False)
        regular = ExamInvitation(exam_id=exam.id, invitee_email="a@test.com")
        flagged = ExamInvitation(exam_id=exam.id, invitee_email="b@test.com", require_camera=True)
        assert invitation_requires_camera(exam, regular) is False
        assert invitation_requires_camera(exam, flagged) is True

    def test_attempt_uses_camera_when_verified(self):
        exam = _exam(require_camera=False)
        attempt = ExamAttempt(invitation_id=uuid4(), exam_id=exam.id, camera_verified=True)
        assert attempt_uses_camera(exam, attempt) is True
        attempt.camera_verified = False
        assert attempt_uses_camera(exam, attempt) is False


class TestStartAttemptWithInvitationCamera:
    def test_blocks_flagged_invitee_without_camera(self):
        exam = _exam(require_camera=False)
        invitation = ExamInvitation(
            exam_id=exam.id, invitee_email="s@test.com", token="t", require_camera=True
        )
        use_case = _start_use_case(exam, invitation)
        with pytest.raises(ValidationError, match="Camera verification"):
            use_case.execute("t", camera_verified=False, full_name="Juan Pérez")

    def test_flagged_invitee_starts_with_camera(self):
        exam = _exam(require_camera=False)
        invitation = ExamInvitation(
            exam_id=exam.id, invitee_email="s@test.com", token="t", require_camera=True
        )
        attempt = _start_use_case(exam, invitation).execute(
            "t", camera_verified=True, full_name="Juan Pérez"
        )
        assert attempt.camera_verified is True

    def test_regular_invitee_starts_without_camera(self):
        exam = _exam(require_camera=False)
        invitation = ExamInvitation(exam_id=exam.id, invitee_email="s@test.com", token="t")
        attempt = _start_use_case(exam, invitation).execute(
            "t", camera_verified=True, full_name="Juan Pérez"
        )
        assert attempt.camera_verified is False


class TestInviteWithCamera:
    @pytest.mark.asyncio
    async def test_invite_sets_camera_flag(self):
        owner_id = uuid4()
        exam = _exam(require_camera=False, owner_id=owner_id)
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = exam
        invitation_repo = MagicMock()
        invitation_repo.create.side_effect = lambda inv: inv
        invitation_repo.update.side_effect = lambda inv: inv
        attempt_repo = MagicMock()
        attempt_repo.count_finished_for_email.return_value = 0
        attempt_repo.has_in_progress_attempt_for_email.return_value = False
        email_service = MagicMock()
        email_service.send_exam_invitation = AsyncMock(return_value=True)

        use_case = InviteToExamUseCase(
            exam_repo, invitation_repo, attempt_repo, email_service, "http://localhost"
        )
        invitations = await use_case.execute(
            owner_id, exam.id, ["a@test.com"], require_camera=True
        )

        assert invitations[0].require_camera is True


class TestUpdateInvitationCamera:
    def _setup(self, exam_require_camera=False, in_progress=None):
        owner_id = uuid4()
        exam = _exam(require_camera=exam_require_camera, owner_id=owner_id)
        invitation = ExamInvitation(exam_id=exam.id, invitee_email="a@test.com")
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = exam
        invitation_repo = MagicMock()
        invitation_repo.get_by_id.return_value = invitation
        invitation_repo.update.side_effect = lambda inv: inv
        attempt_repo = MagicMock()
        attempt_repo.get_in_progress_by_invitation.return_value = in_progress
        use_case = UpdateInvitationCameraUseCase(exam_repo, invitation_repo, attempt_repo)
        return use_case, owner_id, exam, invitation

    def test_enables_camera_for_invitee(self):
        use_case, owner_id, exam, invitation = self._setup()
        result = use_case.execute(owner_id, exam.id, invitation.id, True)
        assert result.require_camera is True

    def test_rejects_when_exam_already_requires_camera(self):
        use_case, owner_id, exam, invitation = self._setup(exam_require_camera=True)
        with pytest.raises(ValidationError, match="ya exige cámara"):
            use_case.execute(owner_id, exam.id, invitation.id, True)

    def test_rejects_change_during_attempt(self):
        attempt = ExamAttempt(invitation_id=uuid4(), exam_id=uuid4(), status=AttemptStatus.IN_PROGRESS)
        use_case, owner_id, exam, invitation = self._setup(in_progress=attempt)
        with pytest.raises(ValidationError, match="presenta el examen"):
            use_case.execute(owner_id, exam.id, invitation.id, True)


class TestSnapshotWithInvitationCamera:
    def test_accepts_snapshot_for_camera_attempt_on_exam_without_camera(self):
        exam = _exam(require_camera=False)
        attempt = ExamAttempt(
            invitation_id=uuid4(),
            exam_id=exam.id,
            status=AttemptStatus.IN_PROGRESS,
            camera_verified=True,
        )
        attempt_repo = MagicMock()
        attempt_repo.get_by_id.return_value = attempt
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = exam
        snapshot_repo = MagicMock()
        snapshot_repo.count_by_type.return_value = 0
        snapshot_repo.create.side_effect = lambda snap: snap

        use_case = SaveAttemptSnapshotUseCase(attempt_repo, exam_repo, snapshot_repo)
        snapshot = use_case.execute(attempt.id, SnapshotType.START, "/uploads/x.jpg")

        assert snapshot.image_url == "/uploads/x.jpg"
