from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import logging
from uuid import UUID

from app.application.attempt_access import (
    count_finished_attempts,
    compute_attempt_cooldown_remaining_seconds,
    get_in_progress_attempt,
    has_exhausted_attempts,
    is_finished_attempt,
    resolve_attempt_start,
)
from app.application.camera_policy import (
    attempt_requires_video,
    attempt_uses_camera,
    invitation_requires_camera,
)
from app.application.exam_passing import InvalidPassingScoreError, resolve_passing_score
from app.application.attempt_fraud import compute_attempt_fraud_score, resolve_final_attempt
from app.application.proctoring_sensitivity import scale_fraud_confidence, should_flag_fraud
from app.application.attempt_questions import (
    assign_attempt_questions,
    get_attempt_question_id_set,
    resolve_attempt_question_configs,
    summarize_attempt_answers,
)
from app.application.attempt_scoring import (
    compute_attempt_score,
    distribute_question_points,
    points_for_question,
)
from app.application.exam_timing import (
    get_remaining_seconds,
    get_total_exam_seconds,
    is_exam_closed,
    is_exam_not_yet_open,
    is_exam_time_expired,
    ANSWER_GRACE_SECONDS,
)
from app.application.question_backup import build_backup_payload, parse_backup_payload, parse_question_item
from app.domain.entities import (
    Answer,
    AttemptSnapshot,
    Exam,
    ExamAttempt,
    ExamBankConfig,
    ExamInvitation,
    ExamQuestionConfig,
    ProctoringEvent,
    Question,
    QuestionBank,
    QuestionOption,
    Topic,
    User,
)
from app.domain.enums import (
    AttemptPolicy,
    AttemptStatus,
    ExamStatus,
    InvitationStatus,
    ProctoringEventType,
    QuestionType,
    SnapshotType,
)
from app.domain.repositories import (
    AnswerRepository,
    AttemptSnapshotRepository,
    AttemptRepository,
    ExamRepository,
    InvitationRepository,
    ProctoringRepository,
    QuestionBankRepository,
    QuestionRepository,
    TopicRepository,
    UserRepository,
)
from app.domain.services import (
    EmailService,
    MfaService,
    PasswordHasher,
    ProctoringService,
    TokenService,
)


logger = logging.getLogger(__name__)


class DomainError(Exception):
    pass


class NotFoundError(DomainError):
    pass


class UnauthorizedError(DomainError):
    pass


class ValidationError(DomainError):
    pass


@dataclass
class RegisterUserInput:
    email: str
    password: str
    full_name: str


@dataclass
class LoginInput:
    email: str
    password: str
    mfa_code: str | None = None


class RegisterUserUseCase:
    def __init__(
        self,
        user_repo: UserRepository,
        password_hasher: PasswordHasher,
    ):
        self._user_repo = user_repo
        self._password_hasher = password_hasher

    def execute(self, input_data: RegisterUserInput) -> User:
        if self._user_repo.get_by_email(input_data.email):
            raise ValidationError("Email already registered")
        user = User(
            email=input_data.email,
            hashed_password=self._password_hasher.hash(input_data.password),
            full_name=input_data.full_name,
        )
        return self._user_repo.create(user)


class LoginUseCase:
    def __init__(
        self,
        user_repo: UserRepository,
        password_hasher: PasswordHasher,
        token_service: TokenService,
        mfa_service: MfaService,
    ):
        self._user_repo = user_repo
        self._password_hasher = password_hasher
        self._token_service = token_service
        self._mfa_service = mfa_service

    def execute(self, input_data: LoginInput):
        user = self._user_repo.get_by_email(input_data.email)
        if not user or not self._password_hasher.verify(input_data.password, user.hashed_password):
            raise UnauthorizedError("Invalid credentials")
        if not user.is_active:
            raise UnauthorizedError("Account disabled")
        if user.mfa_enabled:
            if not input_data.mfa_code or not user.mfa_secret:
                raise UnauthorizedError("MFA code required")
            if not self._mfa_service.verify_code(user.mfa_secret, input_data.mfa_code):
                raise UnauthorizedError("Invalid MFA code")
        return self._token_service.create_token_pair(user.id, user.email)


class SetupMfaUseCase:
    def __init__(self, user_repo: UserRepository, mfa_service: MfaService):
        self._user_repo = user_repo
        self._mfa_service = mfa_service

    def execute(self, user_id: UUID) -> dict:
        user = self._user_repo.get_by_id(user_id)
        if not user:
            raise NotFoundError("User not found")
        secret = self._mfa_service.generate_secret()
        user.mfa_secret = secret
        self._user_repo.update(user)
        return {
            "secret": secret,
            "provisioning_uri": self._mfa_service.get_provisioning_uri(secret, user.email),
        }


class EnableMfaUseCase:
    def __init__(self, user_repo: UserRepository, mfa_service: MfaService):
        self._user_repo = user_repo
        self._mfa_service = mfa_service

    def execute(self, user_id: UUID, code: str) -> User:
        user = self._user_repo.get_by_id(user_id)
        if not user or not user.mfa_secret:
            raise NotFoundError("MFA not set up")
        if not self._mfa_service.verify_code(user.mfa_secret, code):
            raise ValidationError("Invalid MFA code")
        user.mfa_enabled = True
        return self._user_repo.update(user)


class CreateQuestionBankUseCase:
    def __init__(self, bank_repo: QuestionBankRepository):
        self._bank_repo = bank_repo

    def execute(self, owner_id: UUID, name: str, description: str = "") -> QuestionBank:
        name = name.strip()
        if not name:
            raise ValidationError("Bank name is required")
        bank = QuestionBank(name=name, description=description, owner_id=owner_id)
        return self._bank_repo.create(bank)


class UpdateQuestionBankUseCase:
    def __init__(self, bank_repo: QuestionBankRepository):
        self._bank_repo = bank_repo

    def execute(self, owner_id: UUID, bank_id: UUID, name: str, description: str = "") -> QuestionBank:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")
        name = name.strip()
        if not name:
            raise ValidationError("Bank name is required")
        bank.name = name
        bank.description = description
        return self._bank_repo.update(bank)


class DeleteQuestionBankUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        exam_repo: ExamRepository,
    ):
        self._bank_repo = bank_repo
        self._exam_repo = exam_repo

    def execute(self, owner_id: UUID, bank_id: UUID) -> None:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        if self._exam_repo.count_by_question_bank(bank_id) > 0:
            raise ValidationError("No se puede eliminar un banco usado por exámenes")

        if not self._bank_repo.delete(bank_id):
            raise NotFoundError("Question bank not found")


class CreateTopicUseCase:
    def __init__(self, topic_repo: TopicRepository):
        self._topic_repo = topic_repo

    def execute(self, owner_id: UUID, name: str, description: str = "") -> Topic:
        name = name.strip()
        if not name:
            raise ValidationError("Topic name is required")
        topic = Topic(name=name, description=description, owner_id=owner_id)
        return self._topic_repo.create(topic)


class UpdateTopicUseCase:
    def __init__(self, topic_repo: TopicRepository):
        self._topic_repo = topic_repo

    def execute(self, owner_id: UUID, topic_id: UUID, name: str, description: str = "") -> Topic:
        topic = self._topic_repo.get_by_id(topic_id)
        if not topic or topic.owner_id != owner_id:
            raise NotFoundError("Topic not found")
        name = name.strip()
        if not name:
            raise ValidationError("Topic name is required")
        topic.name = name
        topic.description = description
        return self._topic_repo.update(topic)


class DeleteTopicUseCase:
    def __init__(self, topic_repo: TopicRepository):
        self._topic_repo = topic_repo

    def execute(self, owner_id: UUID, topic_id: UUID) -> None:
        topic = self._topic_repo.get_by_id(topic_id)
        if not topic or topic.owner_id != owner_id:
            raise NotFoundError("Topic not found")
        self._topic_repo.delete(topic_id)


class CreateQuestionUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        topic_repo: TopicRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._topic_repo = topic_repo

    def execute(
        self,
        owner_id: UUID,
        bank_id: UUID,
        text: str,
        question_type: QuestionType,
        time_seconds: int,
        options: list[dict],
        topic_id: UUID | None = None,
        image_url: str | None = None,
    ) -> Question:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")
        if topic_id:
            topic = self._topic_repo.get_by_id(topic_id)
            if not topic or topic.owner_id != owner_id:
                raise NotFoundError("Topic not found")
        if question_type != QuestionType.OPEN and not options:
            raise ValidationError("Options required for non-open questions")
        question_options = [
            QuestionOption(text=o["text"], is_correct=o.get("is_correct", False), order=i)
            for i, o in enumerate(options)
        ]
        question = Question(
            text=text,
            question_type=question_type,
            topic_id=topic_id,
            time_seconds=time_seconds,
            owner_id=owner_id,
            image_url=image_url,
            options=question_options,
        )
        return self._question_repo.create_in_bank(bank_id, question)


class UpdateQuestionUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        topic_repo: TopicRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._topic_repo = topic_repo

    def execute(
        self,
        owner_id: UUID,
        bank_id: UUID,
        question_id: UUID,
        text: str,
        question_type: QuestionType,
        time_seconds: int,
        options: list[dict],
        topic_id: UUID | None = None,
        image_url: str | None = None,
    ) -> Question:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        question = self._question_repo.get_by_id_in_bank(bank_id, question_id)
        if not question or question.owner_id != owner_id:
            raise NotFoundError("Question not found")

        if topic_id:
            topic = self._topic_repo.get_by_id(topic_id)
            if not topic or topic.owner_id != owner_id:
                raise NotFoundError("Topic not found")

        if question_type != QuestionType.OPEN and not options:
            raise ValidationError("Options required for non-open questions")

        question.text = text
        question.question_type = question_type
        question.topic_id = topic_id
        question.time_seconds = time_seconds
        if image_url is not None:
            question.image_url = image_url
        question.options = [
            QuestionOption(text=o["text"], is_correct=o.get("is_correct", False), order=i)
            for i, o in enumerate(options)
        ]
        return self._question_repo.update(question)


class DeleteQuestionUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        exam_repo: ExamRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._exam_repo = exam_repo

    def execute(self, owner_id: UUID, bank_id: UUID, question_id: UUID) -> None:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        question = self._question_repo.get_by_id_in_bank(bank_id, question_id)
        if not question or question.owner_id != owner_id:
            raise NotFoundError("Question not found")

        if self._exam_repo.count_exams_using_question(question_id) > 0:
            raise ValidationError("No se puede eliminar una pregunta usada en exámenes")

        if not self._question_repo.delete(question_id):
            raise NotFoundError("Question not found")


class DuplicateQuestionUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        upload_dir: str,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._upload_dir = upload_dir

    def execute(self, owner_id: UUID, bank_id: UUID, question_id: UUID) -> Question:
        from app.infrastructure.services.upload_cleanup import copy_uploaded_file

        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        source = self._question_repo.get_by_id_in_bank(bank_id, question_id)
        if not source or source.owner_id != owner_id:
            raise NotFoundError("Question not found")

        image_url = copy_uploaded_file(self._upload_dir, source.image_url)

        duplicate = Question(
            text=f"{source.text} (copia)",
            question_type=source.question_type,
            topic_id=source.topic_id,
            time_seconds=source.time_seconds,
            owner_id=owner_id,
            image_url=image_url,
            options=[
                QuestionOption(text=opt.text, is_correct=opt.is_correct, order=opt.order)
                for opt in source.options
            ],
        )
        return self._question_repo.create_in_bank(bank_id, duplicate)


class ExportQuestionBankBackupUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo

    def execute(self, owner_id: UUID, bank_id: UUID) -> dict:
        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")
        questions = self._question_repo.list_by_bank(bank_id)
        return build_backup_payload(bank, questions)


class ExportQuestionBankExcelUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo

    def execute(self, owner_id: UUID, bank_id: UUID) -> tuple[bytes, str]:
        from app.application.question_bank_export import build_export_filename, build_question_bank_workbook
        from app.application.question_backup import build_backup_payload

        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        questions = self._question_repo.list_by_bank(bank_id)
        payload = build_backup_payload(bank, questions)
        payload["bank_description"] = bank.description
        payload["total_questions"] = len(questions)
        content = build_question_bank_workbook(payload)
        filename = build_export_filename(payload)
        return content, filename


class RestoreQuestionBankBackupUseCase:
    def __init__(
        self,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        topic_repo: TopicRepository,
        exam_repo: ExamRepository,
    ):
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._topic_repo = topic_repo
        self._exam_repo = exam_repo

    def execute(
        self,
        owner_id: UUID,
        bank_id: UUID,
        backup_data: dict,
        mode: str = "append",
    ) -> dict:
        if mode not in ("append", "replace"):
            raise ValidationError("Modo de restauración inválido")

        bank = self._bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")

        try:
            raw_questions = parse_backup_payload(backup_data)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc

        deleted_count = 0
        if mode == "replace":
            for question in self._question_repo.list_by_bank(bank_id):
                if self._exam_repo.count_exams_using_question(question.id) == 0:
                    self._question_repo.delete(question.id)
                    deleted_count += 1

        imported_count = 0
        errors: list[str] = []
        topic_cache: dict[str, UUID | None] = {"": None}

        for index, raw_item in enumerate(raw_questions, start=1):
            try:
                item = parse_question_item(raw_item)
            except ValueError as exc:
                errors.append(f"Pregunta {index}: {exc}")
                continue

            if item["question_type"] != QuestionType.OPEN and not item["options"]:
                errors.append(f"Pregunta {index}: se requieren opciones")
                continue

            topic_id = self._resolve_topic_id(owner_id, item["topic_name"], topic_cache)
            question_options = [
                QuestionOption(text=o["text"], is_correct=o.get("is_correct", False), order=i)
                for i, o in enumerate(item["options"])
            ]
            question = Question(
                text=item["text"],
                question_type=item["question_type"],
                topic_id=topic_id,
                time_seconds=item["time_seconds"],
                owner_id=owner_id,
                image_url=None,
                options=question_options,
            )
            self._question_repo.create_in_bank(bank_id, question)
            imported_count += 1

        if imported_count == 0 and errors:
            raise ValidationError(errors[0])

        return {
            "imported_count": imported_count,
            "deleted_count": deleted_count,
            "skipped_count": len(errors),
            "errors": errors,
        }

    def _resolve_topic_id(
        self,
        owner_id: UUID,
        topic_name: str | None,
        cache: dict[str, UUID | None],
    ) -> UUID | None:
        if not topic_name:
            return None
        key = topic_name.lower()
        if key in cache:
            return cache[key]
        topics = self._topic_repo.list_by_owner(owner_id)
        for topic in topics:
            if topic.name.lower() == key:
                cache[key] = topic.id
                return topic.id
        created = self._topic_repo.create(Topic(name=topic_name, owner_id=owner_id))
        cache[key] = created.id
        return created.id


def _resolve_exam_schedule(
    exam_data: dict, *, require_future_close: bool = True
) -> tuple[datetime, datetime]:
    closes_at = exam_data["closes_at"]
    if closes_at.tzinfo is None:
        closes_at = closes_at.replace(tzinfo=timezone.utc)

    starts_at = exam_data.get("starts_at") or datetime.now(timezone.utc)
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=timezone.utc)

    if require_future_close and closes_at <= datetime.now(timezone.utc):
        raise ValidationError("La fecha de cierre debe ser futura")
    if starts_at >= closes_at:
        raise ValidationError("La fecha de inicio debe ser anterior a la fecha de cierre")

    return starts_at, closes_at


def _resolve_exam_passing_score(exam_data: dict, total_score: float) -> float:
    try:
        return resolve_passing_score(exam_data.get("passing_score"), total_score)
    except InvalidPassingScoreError as error:
        raise ValidationError(str(error)) from error


def _resolve_attempt_cooldown_settings(exam_data: dict) -> tuple[bool, int]:
    enabled = bool(exam_data.get("attempt_cooldown_enabled", False))
    seconds = int(exam_data.get("attempt_cooldown_seconds", 0) or 0)
    max_attempts = int(exam_data.get("max_attempts", 1))

    if not enabled:
        return False, 0
    if max_attempts < 2:
        raise ValidationError("La espera entre intentos requiere al menos 2 intentos")
    if seconds < 1:
        raise ValidationError("Debe indicar los segundos de espera entre intentos")
    return True, seconds


def _resolve_duration_minutes(exam_data: dict) -> int | None:
    """La duración total solo aplica cuando no se controla el tiempo por pregunta."""
    if exam_data.get("enforce_question_time", False):
        return None
    value = exam_data.get("duration_minutes")
    if value in (None, ""):
        return None
    minutes = int(value)
    if minutes < 1:
        raise ValidationError("La duración del examen debe ser de al menos 1 minuto")
    return minutes


def _resolve_camera_settings(exam_data: dict) -> tuple[bool, bool]:
    require_camera = bool(exam_data.get("require_camera", True))
    require_attempt_video = bool(exam_data.get("require_attempt_video", False))
    if not require_camera:
        require_attempt_video = False
    return require_camera, require_attempt_video


def _resolve_exam_bank_configs(
    owner_id: UUID,
    exam_data: dict,
    bank_repo: QuestionBankRepository,
    question_repo: QuestionRepository,
) -> list[ExamBankConfig]:
    """Valida los bancos del examen y la cantidad de preguntas a tomar de cada uno.

    Acepta `bank_configs` (varios bancos) o, por compatibilidad, `question_bank_id`
    + `question_count` (banco único).
    """
    raw_configs = list(exam_data.get("bank_configs") or [])
    if not raw_configs and exam_data.get("question_bank_id"):
        raw_configs = [
            {
                "question_bank_id": exam_data["question_bank_id"],
                "question_count": exam_data.get("question_count", 0),
            }
        ]
    if not raw_configs:
        raise ValidationError("Debe seleccionar al menos un banco de preguntas")

    configs: list[ExamBankConfig] = []
    seen: set[UUID] = set()
    for raw in raw_configs:
        bank_id = raw["question_bank_id"]
        bank_id = bank_id if isinstance(bank_id, UUID) else UUID(str(bank_id))
        count = int(raw.get("question_count") or 0)
        if bank_id in seen:
            raise ValidationError("Un banco de preguntas no puede repetirse en el examen")
        seen.add(bank_id)

        bank = bank_repo.get_by_id(bank_id)
        if not bank or bank.owner_id != owner_id:
            raise NotFoundError("Question bank not found")
        if count < 1:
            raise ValidationError(f"Indique la cantidad de preguntas del banco '{bank.name}'")
        available = len(question_repo.list_by_bank(bank_id))
        if available < count:
            raise ValidationError(
                f"El banco '{bank.name}' solo tiene {available} preguntas (se pidieron {count})"
            )
        configs.append(ExamBankConfig(question_bank_id=bank_id, question_count=count))
    return configs


class CreateExamUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
    ):
        self._exam_repo = exam_repo
        self._bank_repo = bank_repo
        self._question_repo = question_repo

    def execute(self, owner_id: UUID, exam_data: dict) -> Exam:
        bank_configs = _resolve_exam_bank_configs(
            owner_id, exam_data, self._bank_repo, self._question_repo
        )
        exam_data = {
            **exam_data,
            "question_count": sum(config.question_count for config in bank_configs),
        }

        if exam_data.get("random_selection", True):
            selected = []
            configs = []
        else:
            selected_ids = exam_data.get("selected_question_ids", [])
            if len(selected_ids) != exam_data["question_count"]:
                raise ValidationError("Must select exact question count")
            selected = self._question_repo.list_by_ids(selected_ids)
            point_shares = distribute_question_points(
                exam_data["total_score"], exam_data["question_count"]
            )
            configs = [
                ExamQuestionConfig(
                    question_id=q.id,
                    order=i,
                    points=point_shares[i],
                    time_seconds=q.time_seconds,
                )
                for i, q in enumerate(selected)
            ]

        starts_at, closes_at = _resolve_exam_schedule(exam_data)

        cooldown_enabled, cooldown_seconds = _resolve_attempt_cooldown_settings(exam_data)
        require_camera, require_attempt_video = _resolve_camera_settings(exam_data)

        exam = Exam(
            title=exam_data["title"],
            description=exam_data.get("description", ""),
            owner_id=owner_id,
            question_bank_id=bank_configs[0].question_bank_id,
            mode=exam_data["mode"],
            total_score=exam_data["total_score"],
            question_count=exam_data["question_count"],
            starts_at=starts_at,
            closes_at=closes_at,
            random_selection=exam_data.get("random_selection", True),
            enforce_question_time=exam_data.get("enforce_question_time", False),
            duration_minutes=_resolve_duration_minutes(exam_data),
            require_camera=require_camera,
            require_attempt_video=require_attempt_video,
            max_attempts=exam_data.get("max_attempts", 1),
            attempt_policy=exam_data.get("attempt_policy", AttemptPolicy.FLEXIBLE),
            proctoring_sensitivity=exam_data.get("proctoring_sensitivity", 0.4),
            passing_score=_resolve_exam_passing_score(exam_data, exam_data["total_score"]),
            attempt_cooldown_enabled=cooldown_enabled,
            attempt_cooldown_seconds=cooldown_seconds,
            selected_question_ids=[q.id for q in selected],
            question_configs=configs,
            bank_configs=bank_configs,
        )
        return self._exam_repo.create(exam)


class UpdateExamUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        bank_repo: QuestionBankRepository,
        question_repo: QuestionRepository,
        attempt_repo: AttemptRepository,
    ):
        self._exam_repo = exam_repo
        self._bank_repo = bank_repo
        self._question_repo = question_repo
        self._attempt_repo = attempt_repo

    def execute(self, owner_id: UUID, exam_id: UUID, exam_data: dict) -> Exam:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        attempts = self._attempt_repo.list_by_exam(exam_id)
        has_attempts = len(attempts) > 0

        if has_attempts:
            exam.title = exam_data["title"]
            exam.description = exam_data.get("description", "")
            # La nota de aprobación no recalifica intentos: solo cambia quién aprueba.
            if exam_data.get("passing_score") is not None:
                exam.passing_score = _resolve_exam_passing_score(exam_data, exam.total_score)
            return self._exam_repo.update(exam)

        bank_configs = _resolve_exam_bank_configs(
            owner_id, exam_data, self._bank_repo, self._question_repo
        )
        exam_data = {
            **exam_data,
            "question_count": sum(config.question_count for config in bank_configs),
        }

        if exam_data.get("random_selection", True):
            selected_ids: list = []
            configs = []
        else:
            selected_ids = list(exam_data.get("selected_question_ids") or [])
            # El formulario de edición no envía las preguntas fijas; conservar las actuales.
            if not selected_ids and exam.selected_question_ids:
                selected_ids = list(exam.selected_question_ids)
            if len(selected_ids) != exam_data["question_count"]:
                raise ValidationError("Must select exact question count")
            selected = self._question_repo.list_by_ids(selected_ids)
            if len(selected) != len(selected_ids):
                raise ValidationError("Some selected questions were not found")
            point_shares = distribute_question_points(
                exam_data["total_score"], exam_data["question_count"]
            )
            configs = [
                ExamQuestionConfig(
                    question_id=q.id,
                    order=i,
                    points=point_shares[i],
                    time_seconds=q.time_seconds,
                )
                for i, q in enumerate(selected)
            ]

        starts_at, closes_at = _resolve_exam_schedule(exam_data, require_future_close=False)

        cooldown_enabled, cooldown_seconds = _resolve_attempt_cooldown_settings(exam_data)
        require_camera, require_attempt_video = _resolve_camera_settings(exam_data)

        exam.title = exam_data["title"]
        exam.description = exam_data.get("description", "")
        exam.question_bank_id = bank_configs[0].question_bank_id
        exam.bank_configs = bank_configs
        exam.mode = exam_data["mode"]
        exam.total_score = exam_data["total_score"]
        exam.question_count = exam_data["question_count"]
        exam.starts_at = starts_at
        exam.closes_at = closes_at
        exam.random_selection = exam_data.get("random_selection", True)
        exam.enforce_question_time = exam_data.get("enforce_question_time", False)
        exam.duration_minutes = _resolve_duration_minutes(exam_data)
        exam.require_camera = require_camera
        exam.require_attempt_video = require_attempt_video
        exam.max_attempts = exam_data.get("max_attempts", 1)
        exam.attempt_policy = exam_data.get("attempt_policy", AttemptPolicy.FLEXIBLE)
        exam.proctoring_sensitivity = exam_data.get("proctoring_sensitivity", exam.proctoring_sensitivity)
        exam.passing_score = _resolve_exam_passing_score(exam_data, exam_data["total_score"])
        exam.attempt_cooldown_enabled = cooldown_enabled
        exam.attempt_cooldown_seconds = cooldown_seconds
        exam.selected_question_ids = selected_ids
        exam.question_configs = configs
        return self._exam_repo.update(exam)


CLONE_TITLE_PREFIX = "Copia de "
MAX_EXAM_TITLE_LENGTH = 255


def build_clone_title(title: str) -> str:
    return f"{CLONE_TITLE_PREFIX}{title}"[:MAX_EXAM_TITLE_LENGTH]


def resolve_clone_schedule(
    starts_at: datetime, closes_at: datetime, now: datetime | None = None
) -> tuple[datetime, datetime]:
    """Conserva las fechas si siguen vigentes; si ya cerró, mueve la ventana a partir de ahora.

    Al desplazarla se conserva la duración original de la ventana de disponibilidad.
    """
    now = now or datetime.now(timezone.utc)
    if starts_at.tzinfo is None:
        starts_at = starts_at.replace(tzinfo=timezone.utc)
    if closes_at.tzinfo is None:
        closes_at = closes_at.replace(tzinfo=timezone.utc)
    if closes_at > now:
        return starts_at, closes_at
    window = closes_at - starts_at
    if window.total_seconds() <= 0:
        window = timedelta(days=7)
    return now, now + window


class CloneExamUseCase:
    """Crea un examen nuevo con la misma configuración de otro.

    Solo se copia la configuración: no se copian invitaciones, intentos, respuestas
    ni evidencias. El examen clonado queda en borrador.
    """

    def __init__(self, exam_repo: ExamRepository):
        self._exam_repo = exam_repo

    def execute(self, owner_id: UUID, exam_id: UUID) -> Exam:
        source = self._exam_repo.get_by_id(exam_id)
        if not source or source.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        starts_at, closes_at = resolve_clone_schedule(source.starts_at, source.closes_at)
        clone = Exam(
            title=build_clone_title(source.title),
            description=source.description,
            owner_id=owner_id,
            question_bank_id=source.question_bank_id,
            mode=source.mode,
            total_score=source.total_score,
            question_count=source.question_count,
            starts_at=starts_at,
            closes_at=closes_at,
            random_selection=source.random_selection,
            enforce_question_time=source.enforce_question_time,
            duration_minutes=source.duration_minutes,
            require_camera=source.require_camera,
            require_attempt_video=source.require_camera and source.require_attempt_video,
            max_attempts=source.max_attempts,
            attempt_policy=source.attempt_policy,
            proctoring_sensitivity=source.proctoring_sensitivity,
            passing_score=source.passing_score,
            attempt_cooldown_enabled=source.attempt_cooldown_enabled,
            attempt_cooldown_seconds=source.attempt_cooldown_seconds,
            status=ExamStatus.DRAFT,
            selected_question_ids=list(source.selected_question_ids),
            question_configs=[replace(config) for config in source.question_configs],
            bank_configs=[replace(config) for config in source.bank_configs],
        )
        return self._exam_repo.create(clone)


class DeleteExamUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        attempt_repo: AttemptRepository,
        snapshot_repo: AttemptSnapshotRepository,
        upload_dir: str,
    ):
        self._exam_repo = exam_repo
        self._attempt_repo = attempt_repo
        self._snapshot_repo = snapshot_repo
        self._upload_dir = upload_dir

    def execute(self, owner_id: UUID, exam_id: UUID) -> None:
        from app.infrastructure.services.upload_cleanup import delete_uploaded_file

        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        attempts = self._attempt_repo.list_by_exam(exam_id)
        for attempt in attempts:
            snapshots = self._snapshot_repo.list_by_attempt(attempt.id)
            for snapshot in snapshots:
                delete_uploaded_file(self._upload_dir, snapshot.image_url)
            delete_uploaded_file(self._upload_dir, attempt.attempt_video_url)

        if not self._exam_repo.delete(exam_id):
            raise NotFoundError("Exam not found")


class InviteToExamUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
        email_service: EmailService,
        frontend_url: str,
    ):
        self._exam_repo = exam_repo
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo
        self._email_service = email_service
        self._frontend_url = frontend_url

    async def execute(
        self,
        owner_id: UUID,
        exam_id: UUID,
        emails: list[str],
        require_camera: bool = False,
    ) -> list[ExamInvitation]:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        # Si el examen ya exige cámara, el ajuste por invitado es redundante.
        invitee_requires_camera = bool(require_camera) and not exam.require_camera

        invitations = []
        for email in emails:
            normalized_email = email.lower().strip()
            if self._attempt_repo.count_finished_for_email(exam_id, normalized_email) >= exam.max_attempts:
                raise ValidationError(f"El correo {email} agotó los intentos del examen")
            if self._attempt_repo.has_in_progress_attempt_for_email(exam_id, normalized_email):
                raise ValidationError(f"El correo {email} ya tiene este examen en progreso")

            invitation = ExamInvitation(
                exam_id=exam_id,
                invitee_email=normalized_email,
                require_camera=invitee_requires_camera,
            )
            invitation = self._invitation_repo.create(invitation)
            invite_link = f"{self._frontend_url}/exam/take/{invitation.token}"
            logger.info(
                "Procesando invitación: exam_id=%s email=%s link=%s",
                exam_id,
                normalized_email,
                invite_link,
            )
            sent = await self._email_service.send_exam_invitation(
                email,
                exam.title,
                invite_link,
                exam.mode.value,
                starts_at=exam.starts_at,
                closes_at=exam.closes_at,
            )
            invitation.status = InvitationStatus.SENT if sent else InvitationStatus.PENDING
            invitation.sent_at = datetime.now(timezone.utc) if sent else None
            if sent:
                logger.info("Invitación marcada como enviada: email=%s", normalized_email)
            else:
                logger.warning(
                    "Invitación quedó pendiente (correo no enviado): email=%s",
                    normalized_email,
                )
            invitation = self._invitation_repo.update(invitation)
            invitations.append(invitation)
        return invitations


class ListExamInvitationsUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
        frontend_url: str,
    ):
        self._exam_repo = exam_repo
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo
        self._frontend_url = frontend_url

    def execute(self, owner_id: UUID, exam_id: UUID) -> list[dict]:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        invitations = self._invitation_repo.list_by_exam(exam_id)
        attempts_by_invitation: dict[UUID, list[ExamAttempt]] = {}
        for attempt in self._attempt_repo.list_by_exam(exam_id):
            attempts_by_invitation.setdefault(attempt.invitation_id, []).append(attempt)

        return [
            {
                "id": str(invitation.id),
                "invitee_email": invitation.invitee_email,
                "token": invitation.token,
                "status": invitation.status.value,
                "sent_at": invitation.sent_at.isoformat() if invitation.sent_at else None,
                "created_at": invitation.created_at.isoformat() if invitation.created_at else None,
                "attempt_status": self._invitation_attempt_status(
                    attempts_by_invitation.get(invitation.id, [])
                ),
                "attempts_completed": count_finished_attempts(
                    attempts_by_invitation.get(invitation.id, [])
                ),
                "attempts_total": exam.max_attempts,
                "invite_link": f"{self._frontend_url}/exam/take/{invitation.token}",
                "require_camera": invitation.require_camera,
                "camera_required": invitation_requires_camera(exam, invitation),
            }
            for invitation in sorted(invitations, key=lambda i: i.created_at, reverse=True)
        ]

    @staticmethod
    def _invitation_attempt_status(attempts: list[ExamAttempt]) -> str:
        in_progress = next(
            (attempt for attempt in attempts if attempt.status == AttemptStatus.IN_PROGRESS),
            None,
        )
        if in_progress:
            return in_progress.status.value
        if attempts:
            return attempts[-1].status.value
        return "not_started"


class UpdateInvitationCameraUseCase:
    """Activa o desactiva la cámara obligatoria para un invitado concreto."""

    def __init__(
        self,
        exam_repo: ExamRepository,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
    ):
        self._exam_repo = exam_repo
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo

    def execute(
        self, owner_id: UUID, exam_id: UUID, invitation_id: UUID, require_camera: bool
    ) -> ExamInvitation:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        invitation = self._invitation_repo.get_by_id(invitation_id)
        if not invitation or invitation.exam_id != exam_id:
            raise NotFoundError("Invitation not found")

        if exam.require_camera:
            raise ValidationError(
                "El examen ya exige cámara a todos los invitados"
            )

        if invitation.require_camera == bool(require_camera):
            return invitation

        if self._attempt_repo.get_in_progress_by_invitation(invitation_id):
            raise ValidationError(
                "No se puede cambiar el uso de cámara mientras el invitado presenta el examen"
            )

        invitation.require_camera = bool(require_camera)
        return self._invitation_repo.update(invitation)


class DeleteExamInvitationUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
    ):
        self._exam_repo = exam_repo
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo

    def execute(self, owner_id: UUID, exam_id: UUID, invitation_id: UUID) -> None:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        invitation = self._invitation_repo.get_by_id(invitation_id)
        if not invitation or invitation.exam_id != exam_id:
            raise NotFoundError("Invitation not found")

        attempts = self._attempt_repo.list_by_invitation(invitation_id)
        if any(
            attempt.status in (
                AttemptStatus.IN_PROGRESS,
                AttemptStatus.SUBMITTED,
                AttemptStatus.TIMED_OUT,
            )
            for attempt in attempts
        ):
            raise ValidationError("No se puede eliminar una invitación con examen iniciado o completado")

        if not self._invitation_repo.delete(invitation_id):
            raise NotFoundError("Invitation not found")


class DeleteInviteeExamResultsUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        attempt_repo: AttemptRepository,
        invitation_repo: InvitationRepository,
        snapshot_repo: AttemptSnapshotRepository,
        upload_dir: str,
    ):
        self._exam_repo = exam_repo
        self._attempt_repo = attempt_repo
        self._invitation_repo = invitation_repo
        self._snapshot_repo = snapshot_repo
        self._upload_dir = upload_dir

    def execute(self, owner_id: UUID, exam_id: UUID, invitee_email: str) -> dict:
        from app.infrastructure.services.upload_cleanup import delete_uploaded_file

        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        normalized_email = invitee_email.strip()
        if not normalized_email:
            raise ValidationError("Correo inválido")

        attempts = self._attempt_repo.list_by_email(exam_id, normalized_email)
        if not attempts:
            raise NotFoundError("No hay resultados de examen para este invitado")

        deleted_count = 0
        for attempt in attempts:
            snapshots = self._snapshot_repo.list_by_attempt(attempt.id)
            for snapshot in snapshots:
                delete_uploaded_file(self._upload_dir, snapshot.image_url)
            delete_uploaded_file(self._upload_dir, attempt.attempt_video_url)
            if self._attempt_repo.delete(attempt.id):
                deleted_count += 1

        invitations = self._invitation_repo.get_by_exam_and_email(exam_id, normalized_email)
        for invitation in invitations:
            if invitation.status in (InvitationStatus.STARTED, InvitationStatus.COMPLETED):
                invitation.status = (
                    InvitationStatus.SENT if invitation.sent_at else InvitationStatus.PENDING
                )
                self._invitation_repo.update(invitation)

        return {"deleted_attempts": deleted_count}


class ResendExamInvitationUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        invitation_repo: InvitationRepository,
        email_service: EmailService,
        frontend_url: str,
    ):
        self._exam_repo = exam_repo
        self._invitation_repo = invitation_repo
        self._email_service = email_service
        self._frontend_url = frontend_url

    async def execute(self, owner_id: UUID, exam_id: UUID, invitation_id: UUID) -> ExamInvitation:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        invitation = self._invitation_repo.get_by_id(invitation_id)
        if not invitation or invitation.exam_id != exam_id:
            raise NotFoundError("Invitation not found")

        invite_link = f"{self._frontend_url}/exam/take/{invitation.token}"
        sent = await self._email_service.send_exam_invitation(
            invitation.invitee_email,
            exam.title,
            invite_link,
            exam.mode.value,
            starts_at=exam.starts_at,
            closes_at=exam.closes_at,
        )
        invitation.status = InvitationStatus.SENT if sent else InvitationStatus.PENDING
        invitation.sent_at = datetime.now(timezone.utc) if sent else invitation.sent_at
        return self._invitation_repo.update(invitation)


class StartExamAttemptUseCase:
    def __init__(
        self,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
        question_repo: QuestionRepository,
    ):
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo
        self._question_repo = question_repo

    def execute(self, token: str, camera_verified: bool, full_name: str) -> ExamAttempt:
        normalized_name = full_name.strip()
        if len(normalized_name) < 2:
            raise ValidationError("El nombre completo es obligatorio")

        invitation = self._invitation_repo.get_by_token(token)
        if not invitation:
            raise NotFoundError("Invalid invitation token")
        if invitation.status == InvitationStatus.COMPLETED:
            raise ValidationError("El examen ya fue finalizado")

        exam = self._exam_repo.get_by_id(invitation.exam_id)
        if not exam or exam.status == ExamStatus.CLOSED:
            raise ValidationError("Exam is not available")
        if is_exam_not_yet_open(exam):
            raise ValidationError("El examen aún no está disponible. Espere a la fecha de inicio")
        if is_exam_closed(exam):
            raise ValidationError("El examen ya cerró")

        camera_required = invitation_requires_camera(exam, invitation)
        if camera_required and not camera_verified:
            raise ValidationError("Camera verification required")

        email_attempts = self._attempt_repo.list_by_email(
            invitation.exam_id, invitation.invitee_email
        )
        action, existing, next_attempt_number = resolve_attempt_start(
            exam, invitation, email_attempts
        )

        if action == "blocked_exhausted":
            raise ValidationError("Agotó los intentos disponibles para este examen")
        if action == "blocked_other_progress":
            raise ValidationError("Este correo ya tiene un examen en progreso")
        if action == "blocked_sequence":
            raise ValidationError("Debe completar los intentos en orden secuencial")

        if action == "create" and next_attempt_number is not None and next_attempt_number > 1:
            cooldown_remaining = compute_attempt_cooldown_remaining_seconds(exam, email_attempts)
            if cooldown_remaining > 0:
                raise ValidationError(
                    f"Debe esperar {cooldown_remaining} segundos antes de iniciar el siguiente intento"
                )

        camera_ok = bool(camera_verified) if camera_required else False

        if action == "resume" and existing:
            existing.status = AttemptStatus.IN_PROGRESS
            existing.started_at = existing.started_at or datetime.now(timezone.utc)
            if camera_required:
                existing.camera_verified = True
            if not existing.invitee_full_name:
                existing.invitee_full_name = normalized_name
            try:
                assign_attempt_questions(exam, existing, self._question_repo)
            except ValueError as error:
                raise ValidationError(str(error)) from error
            attempt = self._attempt_repo.update(existing)
        elif action == "create" and next_attempt_number is not None:
            now = datetime.now(timezone.utc)
            attempt = ExamAttempt(
                invitation_id=invitation.id,
                exam_id=invitation.exam_id,
                status=AttemptStatus.IN_PROGRESS,
                attempt_number=next_attempt_number,
                invitee_full_name=normalized_name,
                started_at=now,
                camera_verified=camera_ok,
                current_question_index=0,
                locked_question_ids=[],
                current_question_started_at=now,
            )
            try:
                assign_attempt_questions(exam, attempt, self._question_repo)
            except ValueError as error:
                raise ValidationError(str(error)) from error
            attempt = self._attempt_repo.create(attempt)
        else:
            raise ValidationError("No se pudo iniciar el examen")

        invitation.status = InvitationStatus.STARTED
        invitation.decision_deadline_at = None
        self._invitation_repo.update(invitation)
        return attempt


class SubmitAnswerUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        answer_repo: AnswerRepository,
        exam_repo: ExamRepository,
        question_repo: QuestionRepository,
    ):
        self._attempt_repo = attempt_repo
        self._answer_repo = answer_repo
        self._exam_repo = exam_repo
        self._question_repo = question_repo

    def execute(
        self,
        attempt_id: UUID,
        question_id: UUID,
        selected_option_ids: list[UUID],
        open_text: str | None = None,
    ) -> Answer:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam:
            raise NotFoundError("Exam not found")

        self._check_time_limit(attempt, exam)

        question = self._question_repo.get_by_id(question_id)
        if not question:
            raise NotFoundError("Question not found")

        allowed_question_ids = get_attempt_question_id_set(exam, attempt)
        if allowed_question_ids and question_id not in allowed_question_ids:
            raise ValidationError("La pregunta no pertenece a este intento")

        is_correct, points = self._grade_answer(
            question, selected_option_ids, open_text, exam, attempt
        )

        answer = Answer(
            attempt_id=attempt_id,
            question_id=question_id,
            selected_option_ids=selected_option_ids,
            open_text=open_text,
            is_correct=is_correct,
            points_earned=points,
        )
        return self._answer_repo.upsert(answer)

    def _check_time_limit(self, attempt: ExamAttempt, exam: Exam):
        if not attempt.started_at:
            return
        if is_exam_time_expired(exam, attempt, grace_seconds=ANSWER_GRACE_SECONDS):
            attempt.status = AttemptStatus.TIMED_OUT
            self._attempt_repo.update(attempt)
            raise ValidationError("Exam time expired")

    def _grade_answer(
        self,
        question: Question,
        selected_option_ids: list[UUID],
        open_text: str | None,
        exam: Exam,
        attempt: ExamAttempt,
    ) -> tuple[bool | None, float]:
        points_value = points_for_question(exam, attempt, question.id)

        if question.question_type == QuestionType.OPEN:
            return None, 0.0

        # Sin selección = no respondida (p. ej. timeout). No cuenta como incorrecta.
        if not selected_option_ids:
            return None, 0.0

        correct_ids = {o.id for o in question.options if o.is_correct}
        selected_set = set(selected_option_ids)

        if question.question_type == QuestionType.SINGLE_CHOICE:
            is_correct = selected_set == correct_ids and len(correct_ids) == 1
        elif question.question_type == QuestionType.MULTIPLE_CHOICE:
            is_correct = selected_set == correct_ids
        elif question.question_type == QuestionType.TRUE_FALSE:
            is_correct = selected_set == correct_ids
        else:
            is_correct = False

        return is_correct, points_value if is_correct else 0.0


class SaveAttemptProgressUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo

    def execute(
        self,
        attempt_id: UUID,
        current_question_index: int,
        locked_question_ids: list[UUID],
    ) -> ExamAttempt:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam:
            raise NotFoundError("Exam not found")

        max_index = max(exam.question_count - 1, 0)
        if current_question_index > max_index:
            raise ValidationError("Invalid question index")

        if current_question_index != attempt.current_question_index:
            attempt.current_question_started_at = datetime.now(timezone.utc)

        attempt.current_question_index = current_question_index
        attempt.locked_question_ids = locked_question_ids
        return self._attempt_repo.update(attempt)


class SubmitExamUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        answer_repo: AnswerRepository,
        invitation_repo: InvitationRepository,
        exam_repo: ExamRepository,
    ):
        self._attempt_repo = attempt_repo
        self._answer_repo = answer_repo
        self._invitation_repo = invitation_repo
        self._exam_repo = exam_repo

    def execute(self, attempt_id: UUID, skip_video_required: bool = False) -> ExamAttempt:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt:
            raise NotFoundError("Attempt not found")
        if attempt.status == AttemptStatus.SUBMITTED:
            return attempt
        if attempt.status not in (AttemptStatus.IN_PROGRESS, AttemptStatus.TIMED_OUT):
            raise ValidationError("Attempt cannot be submitted")

        answers = self._answer_repo.get_by_attempt(attempt_id)
        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if (
            exam
            and attempt_requires_video(exam)
            and not attempt.attempt_video_url
            and not skip_video_required
        ):
            raise ValidationError("Debe enviar el video del intento antes de finalizar")

        if exam:
            allowed_question_ids = get_attempt_question_id_set(exam, attempt)
            if allowed_question_ids:
                answers = [answer for answer in answers if answer.question_id in allowed_question_ids]
            total_score = compute_attempt_score(exam, attempt, answers)
        else:
            total_score = round(sum(a.points_earned for a in answers), 2)

        attempt.score = total_score
        attempt.status = AttemptStatus.SUBMITTED
        attempt.submitted_at = datetime.now(timezone.utc)
        attempt = self._attempt_repo.update(attempt)

        invitation = self._invitation_repo.get_by_id(attempt.invitation_id)
        if invitation:
            email_attempts = self._attempt_repo.list_by_email(
                attempt.exam_id, invitation.invitee_email
            )
            if exam and has_exhausted_attempts(exam, email_attempts):
                invitation.status = InvitationStatus.COMPLETED
                invitation.decision_deadline_at = None
            else:
                invitation.status = InvitationStatus.STARTED
                from app.application.attempt_decision import build_decision_deadline

                invitation.decision_deadline_at = build_decision_deadline()
            self._invitation_repo.update(invitation)

        return attempt


class FinalizeExpiredAttemptsUseCase:
    """Finaliza en servidor los intentos cuyo tiempo se agotó.

    Cubre el caso en que el invitado cerró el navegador: el intento se califica con
    las respuestas guardadas y las preguntas sin responder cuentan como 0 puntos.
    """

    def __init__(self, attempt_repo: AttemptRepository, submit_use_case: "SubmitExamUseCase"):
        self._attempt_repo = attempt_repo
        self._submit_use_case = submit_use_case

    def execute(self, exam: Exam, attempts: list[ExamAttempt] | None = None) -> list[ExamAttempt]:
        candidates = attempts if attempts is not None else self._attempt_repo.list_by_exam(exam.id)
        finalized: list[ExamAttempt] = []
        for attempt in candidates:
            if attempt.status not in (AttemptStatus.IN_PROGRESS, AttemptStatus.TIMED_OUT):
                continue
            if not attempt.started_at:
                continue
            if attempt.status == AttemptStatus.IN_PROGRESS and not is_exam_time_expired(
                exam, attempt, grace_seconds=ANSWER_GRACE_SECONDS
            ):
                continue
            finalized.append(self._submit_use_case.execute(attempt.id, skip_video_required=True))
        return finalized


class TerminateExamForTabSwitchUseCase:
    def __init__(
        self,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
        proctoring_repo: ProctoringRepository,
        submit_exam_use_case: SubmitExamUseCase,
    ):
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo
        self._proctoring_repo = proctoring_repo
        self._submit_exam_use_case = submit_exam_use_case

    def execute(self, token: str) -> dict:
        invitation = self._invitation_repo.get_by_token(token)
        if not invitation:
            raise NotFoundError("Invalid invitation token")

        email_attempts = self._attempt_repo.list_by_email(
            invitation.exam_id, invitation.invitee_email
        )
        in_progress = get_in_progress_attempt(email_attempts)

        if invitation.status == InvitationStatus.COMPLETED and not in_progress:
            return self._build_response(email_attempts, terminated_now=False)

        if in_progress:
            self._proctoring_repo.create(
                ProctoringEvent(
                    attempt_id=in_progress.id,
                    event_type=ProctoringEventType.TAB_SWITCH,
                    confidence=1.0,
                    metadata={"reason": "Cambio de pestaña o ventana detectado"},
                )
            )
            in_progress.fraud_score = min(1.0, max(in_progress.fraud_score, 1.0))
            self._attempt_repo.update(in_progress)
            self._submit_exam_use_case.execute(in_progress.id, skip_video_required=True)
            email_attempts = self._attempt_repo.list_by_email(
                invitation.exam_id, invitation.invitee_email
            )

        for invite in self._invitation_repo.get_by_exam_and_email(
            invitation.exam_id, invitation.invitee_email
        ):
            if invite.status != InvitationStatus.COMPLETED:
                invite.status = InvitationStatus.COMPLETED
                self._invitation_repo.update(invite)

        return self._build_response(email_attempts, terminated_now=True)

    def _build_response(self, email_attempts: list[ExamAttempt], *, terminated_now: bool) -> dict:
        finished = [attempt for attempt in email_attempts if is_finished_attempt(attempt)]
        final_attempt = resolve_final_attempt(finished)
        return {
            "final_score": final_attempt.score if final_attempt else None,
            "attempt_number": final_attempt.attempt_number if final_attempt else None,
            "exam_finalized": True,
            "terminated_for_violation": True,
            "terminated_now": terminated_now,
            "message": (
                "El examen fue cerrado por cambiar de pestaña o ventana. "
                "No podrás realizar más intentos."
            ),
        }


class FinishExamEarlyUseCase:
    def __init__(
        self,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
    ):
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo

    def execute(self, token: str) -> dict:
        invitation = self._invitation_repo.get_by_token(token)
        if not invitation:
            raise NotFoundError("Invalid invitation token")
        if invitation.status == InvitationStatus.COMPLETED:
            raise ValidationError("El examen ya fue finalizado")

        email_attempts = self._attempt_repo.list_by_email(
            invitation.exam_id, invitation.invitee_email
        )
        finished = [attempt for attempt in email_attempts if is_finished_attempt(attempt)]
        if not finished:
            raise ValidationError("Debe completar al menos un intento antes de finalizar")

        final_attempt = resolve_final_attempt(finished)
        if not final_attempt:
            raise ValidationError("Debe completar al menos un intento antes de finalizar")

        invitation.status = InvitationStatus.COMPLETED
        invitation.decision_deadline_at = None
        self._invitation_repo.update(invitation)

        return {
            "final_score": final_attempt.score,
            "attempt_number": final_attempt.attempt_number,
            "exam_finalized": True,
        }


class PrepareNextAttemptUseCase:
    def __init__(
        self,
        invitation_repo: InvitationRepository,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
    ):
        self._invitation_repo = invitation_repo
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo

    def execute(self, token: str) -> dict:
        invitation = self._invitation_repo.get_by_token(token)
        if not invitation:
            raise NotFoundError("Invalid invitation token")
        if invitation.status == InvitationStatus.COMPLETED:
            raise ValidationError("El examen ya fue finalizado")

        exam = self._exam_repo.get_by_id(invitation.exam_id)
        email_attempts = self._attempt_repo.list_by_email(
            invitation.exam_id, invitation.invitee_email
        )
        if exam and has_exhausted_attempts(exam, email_attempts):
            raise ValidationError("Agotó los intentos disponibles para este examen")
        if get_in_progress_attempt(email_attempts):
            raise ValidationError("Ya hay un intento en progreso")

        finished = [attempt for attempt in email_attempts if is_finished_attempt(attempt)]
        if not finished:
            raise ValidationError("Debe completar al menos un intento antes de continuar")

        invitation.decision_deadline_at = None
        self._invitation_repo.update(invitation)
        return {"prepared": True}


CLIENT_INTEGRITY_EVENT_TYPES = frozenset(
    {
        ProctoringEventType.CLIPBOARD_COPY,
        ProctoringEventType.CLIPBOARD_PASTE,
        ProctoringEventType.IDLE_SUSPICIOUS,
        ProctoringEventType.AI_ASSIST_SUSPECTED,
        ProctoringEventType.DEVTOOLS_SUSPECTED,
        ProctoringEventType.RIGHT_CLICK,
        ProctoringEventType.PRINT_ATTEMPT,
        ProctoringEventType.SHORTCUT_BLOCKED,
    }
)


class ProctoringAnalysisUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
        proctoring_repo: ProctoringRepository,
        proctoring_service: ProctoringService,
        fraud_threshold: float = 0.7,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo
        self._proctoring_repo = proctoring_repo
        self._proctoring_service = proctoring_service
        self._fraud_threshold = fraud_threshold

    def execute(
        self, attempt_id: UUID, frame_data: bytes, mouse_events: list[dict]
    ) -> ProctoringEvent | None:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam or not attempt_uses_camera(exam, attempt):
            return None

        result = self._proctoring_service.analyze_frame(frame_data, mouse_events)
        if not result.fraud_detected:
            return None

        return self._persist_if_flagged(attempt, exam, result)

    def _persist_if_flagged(self, attempt: ExamAttempt, exam: Exam, result) -> ProctoringEvent | None:
        sensitivity = exam.proctoring_sensitivity
        if not should_flag_fraud(result.confidence, sensitivity, self._fraud_threshold):
            return None

        scaled_confidence = scale_fraud_confidence(result.confidence, sensitivity)
        event = ProctoringEvent(
            attempt_id=attempt.id,
            event_type=ProctoringEventType(result.event_type),
            confidence=scaled_confidence,
            metadata={
                **result.details,
                "raw_confidence": result.confidence,
                "proctoring_sensitivity": sensitivity,
            },
        )
        event = self._proctoring_repo.create(event)
        attempt.fraud_score = min(1.0, max(attempt.fraud_score, scaled_confidence))
        self._attempt_repo.update(attempt)
        return event


class MouseIntegrityAnalysisUseCase:
    """Analiza movimiento del mouse sin requerir cámara."""

    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
        proctoring_repo: ProctoringRepository,
        proctoring_service: ProctoringService,
        fraud_threshold: float = 0.7,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo
        self._proctoring_repo = proctoring_repo
        self._proctoring_service = proctoring_service
        self._fraud_threshold = fraud_threshold

    def execute(self, attempt_id: UUID, mouse_events: list[dict]) -> ProctoringEvent | None:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam:
            raise NotFoundError("Exam not found")

        result = self._proctoring_service.analyze_mouse_pattern(mouse_events or [])
        if not result.fraud_detected:
            return None

        sensitivity = exam.proctoring_sensitivity
        if not should_flag_fraud(result.confidence, sensitivity, self._fraud_threshold):
            return None

        scaled_confidence = scale_fraud_confidence(result.confidence, sensitivity)
        event = ProctoringEvent(
            attempt_id=attempt_id,
            event_type=ProctoringEventType.MOUSE_ANOMALY,
            confidence=scaled_confidence,
            metadata={
                **result.details,
                "raw_confidence": result.confidence,
                "proctoring_sensitivity": sensitivity,
                "source": "mouse_integrity",
            },
        )
        event = self._proctoring_repo.create(event)
        attempt.fraud_score = min(1.0, max(attempt.fraud_score, scaled_confidence))
        self._attempt_repo.update(attempt)
        return event


class RecordIntegrityEventUseCase:
    """Registra eventos de integridad reportados por el cliente (sin cámara)."""

    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
        proctoring_repo: ProctoringRepository,
        fraud_threshold: float = 0.7,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo
        self._proctoring_repo = proctoring_repo
        self._fraud_threshold = fraud_threshold

    def execute(
        self,
        attempt_id: UUID,
        event_type: str,
        confidence: float,
        metadata: dict | None = None,
    ) -> ProctoringEvent | None:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam:
            raise NotFoundError("Exam not found")

        try:
            parsed_type = ProctoringEventType(event_type)
        except ValueError as exc:
            raise ValidationError("Tipo de evento de integridad no válido") from exc

        if parsed_type not in CLIENT_INTEGRITY_EVENT_TYPES:
            raise ValidationError("Tipo de evento de integridad no permitido")

        raw_confidence = min(1.0, max(0.0, float(confidence)))
        sensitivity = exam.proctoring_sensitivity
        if not should_flag_fraud(raw_confidence, sensitivity, self._fraud_threshold):
            return None

        scaled_confidence = scale_fraud_confidence(raw_confidence, sensitivity)
        event = ProctoringEvent(
            attempt_id=attempt_id,
            event_type=parsed_type,
            confidence=scaled_confidence,
            metadata={
                **(metadata or {}),
                "raw_confidence": raw_confidence,
                "proctoring_sensitivity": sensitivity,
                "source": "client_integrity",
            },
        )
        event = self._proctoring_repo.create(event)
        attempt.fraud_score = min(1.0, max(attempt.fraud_score, scaled_confidence))
        self._attempt_repo.update(attempt)
        return event


MAX_PROGRESS_SNAPSHOTS = 5


class SaveAttemptVideoUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo

    def execute(self, attempt_id: UUID, video_url: str) -> ExamAttempt:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam or not attempt_requires_video(exam):
            raise ValidationError("Este examen no requiere video del intento")

        if attempt.attempt_video_url:
            return attempt

        attempt.attempt_video_url = video_url
        return self._attempt_repo.update(attempt)


class SaveAttemptSnapshotUseCase:
    def __init__(
        self,
        attempt_repo: AttemptRepository,
        exam_repo: ExamRepository,
        snapshot_repo: AttemptSnapshotRepository,
    ):
        self._attempt_repo = attempt_repo
        self._exam_repo = exam_repo
        self._snapshot_repo = snapshot_repo

    def execute(self, attempt_id: UUID, snapshot_type: SnapshotType, image_url: str) -> AttemptSnapshot:
        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.status != AttemptStatus.IN_PROGRESS:
            raise ValidationError("Attempt not in progress")

        exam = self._exam_repo.get_by_id(attempt.exam_id)
        if not exam or not attempt_uses_camera(exam, attempt):
            raise ValidationError("Este examen no requiere cámara ni capturas")

        if snapshot_type == SnapshotType.START:
            if self._snapshot_repo.count_by_type(attempt_id, SnapshotType.START) >= 1:
                raise ValidationError("Start snapshot already captured")
        elif snapshot_type == SnapshotType.PROGRESS:
            if self._snapshot_repo.count_by_type(attempt_id, SnapshotType.PROGRESS) >= MAX_PROGRESS_SNAPSHOTS:
                raise ValidationError("Maximum progress snapshots reached")
        else:
            raise ValidationError("Invalid snapshot type")

        snapshot = AttemptSnapshot(
            attempt_id=attempt_id,
            snapshot_type=snapshot_type,
            image_url=image_url,
            captured_at=datetime.now(timezone.utc),
        )
        return self._snapshot_repo.create(snapshot)


class GetExamReportUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        attempt_repo: AttemptRepository,
        invitation_repo: InvitationRepository,
        answer_repo: AnswerRepository,
        proctoring_repo: ProctoringRepository,
    ):
        self._exam_repo = exam_repo
        self._attempt_repo = attempt_repo
        self._invitation_repo = invitation_repo
        self._answer_repo = answer_repo
        self._proctoring_repo = proctoring_repo

    def execute(self, owner_id: UUID, exam_id: UUID) -> dict:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        attempts = self._attempt_repo.list_by_exam(exam_id)
        invitations = {i.id: i for i in self._invitation_repo.list_by_exam(exam_id)}

        attempts_by_email: dict[str, list[ExamAttempt]] = {}
        for attempt in attempts:
            invitation = invitations.get(attempt.invitation_id)
            if not invitation:
                continue
            email_key = invitation.invitee_email.lower()
            attempts_by_email.setdefault(email_key, []).append(attempt)

        individual_reports = []
        final_scores: list[float] = []
        completed_correct_counts: list[int] = []
        completed_incorrect_counts: list[int] = []

        for email_attempts in attempts_by_email.values():
            finished = sorted(
                [attempt for attempt in email_attempts if is_finished_attempt(attempt)],
                key=lambda attempt: attempt.attempt_number,
            )
            report_attempt = resolve_final_attempt(finished)
            if not report_attempt:
                report_attempt = max(email_attempts, key=lambda attempt: attempt.attempt_number)

            invitation = invitations.get(report_attempt.invitation_id)
            answers = self._answer_repo.get_by_attempt(report_attempt.id)
            events = self._proctoring_repo.list_by_attempt(report_attempt.id)
            answer_stats = summarize_attempt_answers(exam, report_attempt, answers)
            correct_answers_count = answer_stats["correct_count"]
            incorrect_answers_count = answer_stats["incorrect_count"]
            answers_count = answer_stats["answered_count"]
            fraud_score = compute_attempt_fraud_score(
                report_attempt,
                events,
                exam.proctoring_sensitivity,
            )
            # Preferir recálculo cuando hay respuestas calificadas; si no, usar score guardado.
            recomputed_score = compute_attempt_score(exam, report_attempt, answers)
            has_graded_answers = any(answer.is_correct is True for answer in answers)
            if is_finished_attempt(report_attempt):
                display_score = (
                    recomputed_score
                    if has_graded_answers or report_attempt.score is None
                    else report_attempt.score
                )
            else:
                display_score = report_attempt.score
            if report_attempt.status == AttemptStatus.SUBMITTED and display_score is not None:
                final_scores.append(display_score)
                completed_correct_counts.append(correct_answers_count)
                completed_incorrect_counts.append(incorrect_answers_count)

            individual_reports.append(
                {
                    "attempt_id": str(report_attempt.id),
                    "attempt_number": report_attempt.attempt_number,
                    "attempts_used": len(finished),
                    "invitee_email": invitation.invitee_email if invitation else "",
                    "invitee_full_name": report_attempt.invitee_full_name,
                    "score": display_score,
                    "total_score": exam.total_score,
                    "percentage": (
                        (display_score / exam.total_score * 100)
                        if display_score is not None and exam.total_score
                        else 0
                    ),
                    "status": report_attempt.status.value,
                    "fraud_score": fraud_score,
                    "proctoring_events_count": len(events),
                    "answers_count": answers_count,
                    "correct_answers_count": correct_answers_count,
                    "incorrect_answers_count": incorrect_answers_count,
                    "started_at": report_attempt.started_at.isoformat() if report_attempt.started_at else None,
                    "submitted_at": (
                        report_attempt.submitted_at.isoformat() if report_attempt.submitted_at else None
                    ),
                    "is_final_score": True,
                }
            )

        individual_reports.sort(key=lambda row: row["invitee_email"].lower())

        return {
            "exam_id": str(exam.id),
            "exam_title": exam.title,
            "total_score": exam.total_score,
            "question_count": exam.question_count,
            "individual_reports": individual_reports,
            "summary": {
                "total_invitees": len(invitations),
                "completed": sum(
                    1 for invitation in invitations.values() if invitation.status == InvitationStatus.COMPLETED
                ),
                "average_score": sum(final_scores) / len(final_scores) if final_scores else 0,
                "highest_score": max(final_scores) if final_scores else 0,
                "lowest_score": min(final_scores) if final_scores else 0,
                "average_correct_answers": (
                    sum(completed_correct_counts) / len(completed_correct_counts)
                    if completed_correct_counts
                    else 0
                ),
                "average_incorrect_answers": (
                    sum(completed_incorrect_counts) / len(completed_incorrect_counts)
                    if completed_incorrect_counts
                    else 0
                ),
            },
        }


class GetExamAnalyticsUseCase:
    """Estadísticas grupales del examen para el dashboard del docente."""

    def __init__(
        self,
        exam_repo: ExamRepository,
        attempt_repo: AttemptRepository,
        invitation_repo: InvitationRepository,
        answer_repo: AnswerRepository,
        proctoring_repo: ProctoringRepository,
        question_repo: QuestionRepository,
    ):
        self._exam_repo = exam_repo
        self._attempt_repo = attempt_repo
        self._invitation_repo = invitation_repo
        self._answer_repo = answer_repo
        self._proctoring_repo = proctoring_repo
        self._question_repo = question_repo

    def execute(self, owner_id: UUID, exam_id: UUID) -> dict:
        from app.application.exam_analytics import build_exam_analytics

        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        invitations = self._invitation_repo.list_by_exam(exam_id)
        attempts = self._attempt_repo.list_by_exam(exam_id)

        # Solo se analizan los intentos finales de cada invitado.
        invitations_by_id = {invitation.id: invitation for invitation in invitations}
        finished_by_email: dict[str, list[ExamAttempt]] = {}
        for attempt in attempts:
            invitation = invitations_by_id.get(attempt.invitation_id)
            if invitation and is_finished_attempt(attempt):
                finished_by_email.setdefault(invitation.invitee_email.lower(), []).append(attempt)
        final_attempts = [
            final
            for final in (resolve_final_attempt(items) for items in finished_by_email.values())
            if final
        ]

        answers_by_attempt = {
            attempt.id: self._answer_repo.get_by_attempt(attempt.id) for attempt in final_attempts
        }
        events_by_attempt = {
            attempt.id: self._proctoring_repo.list_by_attempt(attempt.id) for attempt in final_attempts
        }
        question_ids: set[UUID] = set()
        for attempt in final_attempts:
            question_ids.update(
                config.question_id for config in resolve_attempt_question_configs(exam, attempt)
            )
        questions_by_id = {
            question.id: question
            for question in self._question_repo.list_by_ids(list(question_ids))
        }

        return build_exam_analytics(
            exam,
            invitations,
            attempts,
            answers_by_attempt,
            events_by_attempt,
            questions_by_id,
        )


class ExportExamReportUseCase:
    def __init__(self, report_use_case: GetExamReportUseCase):
        self._report_use_case = report_use_case

    def execute(self, owner_id: UUID, exam_id: UUID) -> tuple[bytes, str]:
        from app.application.exam_report_export import build_exam_report_workbook, build_export_filename

        report = self._report_use_case.execute(owner_id, exam_id)
        content = build_exam_report_workbook(report)
        filename = build_export_filename(report)
        return content, filename


class GetAttemptAnswersReportUseCase:
    def __init__(
        self,
        exam_repo: ExamRepository,
        attempt_repo: AttemptRepository,
        invitation_repo: InvitationRepository,
        answer_repo: AnswerRepository,
        question_repo: QuestionRepository,
        snapshot_repo: AttemptSnapshotRepository,
        proctoring_repo: ProctoringRepository | None = None,
    ):
        self._exam_repo = exam_repo
        self._attempt_repo = attempt_repo
        self._invitation_repo = invitation_repo
        self._answer_repo = answer_repo
        self._question_repo = question_repo
        self._snapshot_repo = snapshot_repo
        self._proctoring_repo = proctoring_repo

    def execute(self, owner_id: UUID, exam_id: UUID, attempt_id: UUID) -> dict:
        exam = self._exam_repo.get_by_id(exam_id)
        if not exam or exam.owner_id != owner_id:
            raise NotFoundError("Exam not found")

        attempt = self._attempt_repo.get_by_id(attempt_id)
        if not attempt or attempt.exam_id != exam_id:
            raise NotFoundError("Attempt not found")

        invitation = self._invitation_repo.get_by_id(attempt.invitation_id)
        answers_by_question = {
            answer.question_id: answer for answer in self._answer_repo.get_by_attempt(attempt_id)
        }

        configs = resolve_attempt_question_configs(exam, attempt)
        question_ids = [config.question_id for config in configs]
        questions = {question.id: question for question in self._question_repo.list_by_ids(question_ids)}

        answer_details = []
        seen_question_ids: set[UUID] = set()
        for config in configs:
            if config.question_id in seen_question_ids:
                continue
            seen_question_ids.add(config.question_id)
            question = questions.get(config.question_id)
            if not question:
                continue
            answer = answers_by_question.get(config.question_id)
            selected_options = self._selected_option_texts(question, answer)
            has_response = bool(
                answer
                and (
                    answer.selected_option_ids
                    or (answer.open_text and answer.open_text.strip())
                )
            )
            points_earned = (
                float(config.points)
                if answer is not None and answer.is_correct is True
                else 0.0
            )
            answer_details.append(
                {
                    "question_id": str(question.id),
                    "order": config.order + 1,
                    "question_text": question.text,
                    "question_type": question.question_type.value,
                    "selected_options": selected_options,
                    "correct_options": [option.text for option in question.options if option.is_correct],
                    "open_text": answer.open_text if answer else None,
                    "is_correct": answer.is_correct if answer else None,
                    "points_earned": points_earned,
                    "max_points": config.points,
                    "answered": has_response,
                }
            )

        snapshots = self._snapshot_repo.list_by_attempt(attempt_id)
        integrity_events = (
            self._proctoring_repo.list_by_attempt(attempt_id) if self._proctoring_repo else []
        )
        all_answers = list(answers_by_question.values())
        recomputed_score = compute_attempt_score(exam, attempt, all_answers)
        has_graded_answers = any(answer.is_correct is True for answer in all_answers)
        if is_finished_attempt(attempt):
            display_score = (
                recomputed_score
                if has_graded_answers or attempt.score is None
                else attempt.score
            )
        else:
            display_score = attempt.score

        fraud_score = compute_attempt_fraud_score(
            attempt, integrity_events, exam.proctoring_sensitivity
        )

        return {
            "attempt_id": str(attempt.id),
            "attempt_number": attempt.attempt_number,
            "invitee_email": invitation.invitee_email if invitation else "",
            "invitee_full_name": attempt.invitee_full_name,
            "exam_title": exam.title,
            "score": display_score,
            "total_score": exam.total_score,
            "answers": answer_details,
            "video_url": attempt.attempt_video_url,
            "require_attempt_video": attempt_requires_video(exam),
            "require_camera": attempt_uses_camera(exam, attempt),
            "fraud_score": fraud_score,
            "snapshots": [
                {
                    "id": str(snapshot.id),
                    "snapshot_type": snapshot.snapshot_type.value,
                    "image_url": snapshot.image_url,
                    "captured_at": snapshot.captured_at.isoformat() if snapshot.captured_at else None,
                }
                for snapshot in snapshots
            ],
            "integrity_events": [
                {
                    "id": str(event.id),
                    "event_type": event.event_type.value,
                    "confidence": event.confidence,
                    "metadata": event.metadata or {},
                    "created_at": event.created_at.isoformat() if event.created_at else None,
                }
                for event in integrity_events
            ],
        }

    @staticmethod
    def _selected_option_texts(question: Question, answer: Answer | None) -> list[str]:
        if not answer or not answer.selected_option_ids:
            return []
        selected_ids = set(answer.selected_option_ids)
        return [option.text for option in question.options if option.id in selected_ids]


class ExportExamAttemptsAnswersUseCase:
    def __init__(
        self,
        report_use_case: GetExamReportUseCase,
        answers_use_case: GetAttemptAnswersReportUseCase,
        attempt_repo: AttemptRepository,
    ):
        self._report_use_case = report_use_case
        self._answers_use_case = answers_use_case
        self._attempt_repo = attempt_repo

    def execute(
        self, owner_id: UUID, exam_id: UUID, invitee_email: str | None = None
    ) -> tuple[bytes, str]:
        from app.application.attempt_access import is_finished_attempt
        from app.application.exam_attempts_answers_export import (
            build_attempts_answers_filename,
            build_attempts_answers_workbook,
        )

        report = self._report_use_case.execute(owner_id, exam_id)
        normalized_email = invitee_email.strip() if invitee_email else None
        if normalized_email == "":
            normalized_email = None

        if normalized_email:
            attempts = self._attempt_repo.list_by_email(exam_id, normalized_email)
        else:
            attempts = self._attempt_repo.list_by_exam(exam_id)

        finished_attempts = sorted(
            [attempt for attempt in attempts if is_finished_attempt(attempt)],
            key=lambda attempt: attempt.attempt_number,
        )
        if not finished_attempts:
            raise ValidationError("No hay intentos finalizados para exportar")

        attempt_reports = [
            self._answers_use_case.execute(owner_id, exam_id, attempt.id)
            for attempt in finished_attempts
        ]
        attempt_reports.sort(
            key=lambda item: (item["invitee_email"].lower(), item.get("attempt_number") or 1)
        )

        content = build_attempts_answers_workbook(report["exam_title"], attempt_reports)
        filename = build_attempts_answers_filename(report["exam_title"], normalized_email)
        return content, filename
