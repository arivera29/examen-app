"""Reglas para decidir si un invitado debe presentar el examen con cámara.

La cámara puede exigirse a nivel de examen (``Exam.require_camera``) o solo
para invitados concretos (``ExamInvitation.require_camera``), aunque el examen
no la tenga habilitada.
"""

from typing import Optional

from app.domain.entities import Exam, ExamAttempt, ExamInvitation


def invitation_requires_camera(exam: Exam, invitation: Optional[ExamInvitation]) -> bool:
    """Indica si el invitado debe verificar cámara para iniciar el examen."""
    if exam.require_camera:
        return True
    return bool(invitation and invitation.require_camera)


def attempt_uses_camera(exam: Exam, attempt: Optional[ExamAttempt]) -> bool:
    """Indica si un intento se presenta con cámara (examen o invitación)."""
    if exam.require_camera:
        return True
    return bool(attempt and attempt.camera_verified)


def attempt_requires_video(exam: Exam) -> bool:
    """El video del intento solo aplica cuando el examen exige cámara."""
    return bool(exam.require_camera and exam.require_attempt_video)
