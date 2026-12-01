from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.application.attempt_questions import (
    assign_attempt_questions,
    get_exam_bank_configs,
    select_questions_from_banks,
)
from app.application.exam_timing import get_total_exam_seconds
from app.application.use_cases import CreateExamUseCase, UpdateExamUseCase, ValidationError
from app.domain.entities import (
    Exam,
    ExamAttempt,
    ExamBankConfig,
    Question,
    QuestionBank,
    QuestionOption,
)
from app.domain.enums import ExamMode, QuestionType

FUTURE_CLOSES_AT = datetime.now(timezone.utc) + timedelta(days=7)


def _question(owner_id, text: str, time_seconds: int = 60) -> Question:
    return Question(
        text=text,
        question_type=QuestionType.SINGLE_CHOICE,
        time_seconds=time_seconds,
        owner_id=owner_id,
        options=[QuestionOption(text="A", is_correct=True)],
    )


def _exam(owner_id, bank_configs, random_selection=True) -> Exam:
    return Exam(
        title="Exam",
        description="",
        owner_id=owner_id,
        question_bank_id=bank_configs[0].question_bank_id,
        mode=ExamMode.REAL,
        total_score=10,
        question_count=sum(c.question_count for c in bank_configs),
        closes_at=FUTURE_CLOSES_AT,
        random_selection=random_selection,
        bank_configs=bank_configs,
        id=uuid4(),
    )


class TestSelectQuestionsFromBanks:
    def test_takes_configured_count_from_each_bank(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        questions = {
            bank_a: [_question(owner_id, f"A{i}") for i in range(6)],
            bank_b: [_question(owner_id, f"B{i}") for i in range(4)],
        }
        configs = [ExamBankConfig(bank_a, 3), ExamBankConfig(bank_b, 2)]

        selected = select_questions_from_banks(configs, questions)

        ids_a = {q.id for q in questions[bank_a]}
        ids_b = {q.id for q in questions[bank_b]}
        assert len(selected) == 5
        assert len({q.id for q in selected}) == 5
        assert sum(1 for q in selected if q.id in ids_a) == 3
        assert sum(1 for q in selected if q.id in ids_b) == 2

    def test_raises_when_bank_has_too_few_questions(self):
        owner_id = uuid4()
        bank_a = uuid4()
        with pytest.raises(ValueError):
            select_questions_from_banks(
                [ExamBankConfig(bank_a, 3)],
                {bank_a: [_question(owner_id, "A0")]},
            )

    def test_order_varies_between_selections(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        questions = {
            bank_a: [_question(owner_id, f"A{i}") for i in range(5)],
            bank_b: [_question(owner_id, f"B{i}") for i in range(5)],
        }
        configs = [ExamBankConfig(bank_a, 5), ExamBankConfig(bank_b, 5)]
        orders = {
            tuple(q.id for q in select_questions_from_banks(configs, questions)) for _ in range(20)
        }
        assert len(orders) > 1


class TestAssignAttemptQuestionsMultiBank:
    def test_assigns_questions_per_bank(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        by_bank = {
            bank_a: [_question(owner_id, f"A{i}") for i in range(5)],
            bank_b: [_question(owner_id, f"B{i}") for i in range(5)],
        }
        exam = _exam(owner_id, [ExamBankConfig(bank_a, 2), ExamBankConfig(bank_b, 3)])
        question_repo = MagicMock()
        question_repo.list_by_bank.side_effect = lambda bank_id: by_bank[bank_id]
        attempt = ExamAttempt(invitation_id=uuid4(), exam_id=exam.id)

        assign_attempt_questions(exam, attempt, question_repo)

        ids_a = {q.id for q in by_bank[bank_a]}
        assert len(attempt.selected_question_ids) == 5
        assert sum(1 for qid in attempt.selected_question_ids if qid in ids_a) == 2
        assert [c.order for c in attempt.question_configs] == list(range(5))
        assert round(sum(c.points for c in attempt.question_configs), 2) == exam.total_score

    def test_fixed_selection_order_varies_between_attempts(self):
        owner_id = uuid4()
        bank_a = uuid4()
        questions = [_question(owner_id, f"Q{i}") for i in range(8)]
        exam = _exam(owner_id, [ExamBankConfig(bank_a, 8)], random_selection=False)
        exam.selected_question_ids = [q.id for q in questions]
        question_repo = MagicMock()
        question_repo.list_by_ids.return_value = questions

        orders = set()
        for _ in range(20):
            attempt = ExamAttempt(invitation_id=uuid4(), exam_id=exam.id)
            assign_attempt_questions(exam, attempt, question_repo)
            assert set(attempt.selected_question_ids) == set(exam.selected_question_ids)
            orders.add(tuple(attempt.selected_question_ids))
        assert len(orders) > 1

    def test_legacy_exam_without_bank_configs_uses_single_bank(self):
        owner_id = uuid4()
        bank_id = uuid4()
        exam = _exam(owner_id, [ExamBankConfig(bank_id, 3)])
        exam.bank_configs = []

        assert get_exam_bank_configs(exam) == [ExamBankConfig(bank_id, 3)]


class TestMultiBankTiming:
    def test_estimate_weights_each_bank_average(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        exam = _exam(owner_id, [ExamBankConfig(bank_a, 2), ExamBankConfig(bank_b, 1)])
        bank_questions = {
            bank_a: [_question(owner_id, "A", 30), _question(owner_id, "A", 30)],
            bank_b: [_question(owner_id, "B", 120)],
        }
        assert get_total_exam_seconds(exam, None, bank_questions) == 2 * 30 + 120


def _use_case_repos(owner_id, banks: dict):
    exam_repo = MagicMock()
    exam_repo.create.side_effect = lambda e: e
    exam_repo.update.side_effect = lambda e: e
    bank_repo = MagicMock()
    bank_repo.get_by_id.side_effect = lambda bank_id: (
        QuestionBank(name="Banco", description="", owner_id=owner_id, id=bank_id)
        if bank_id in banks
        else None
    )
    question_repo = MagicMock()
    question_repo.list_by_bank.side_effect = lambda bank_id: banks.get(bank_id, [])
    return exam_repo, bank_repo, question_repo


def _exam_data(bank_configs) -> dict:
    return {
        "title": "Multi",
        "mode": ExamMode.REAL,
        "total_score": 100,
        "closes_at": FUTURE_CLOSES_AT,
        "random_selection": True,
        "bank_configs": bank_configs,
    }


class TestCreateExamMultiBank:
    def test_creates_exam_with_several_banks(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        banks = {
            bank_a: [_question(owner_id, f"A{i}") for i in range(5)],
            bank_b: [_question(owner_id, f"B{i}") for i in range(5)],
        }
        exam_repo, bank_repo, question_repo = _use_case_repos(owner_id, banks)

        exam = CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
            owner_id,
            _exam_data(
                [
                    {"question_bank_id": bank_a, "question_count": 2},
                    {"question_bank_id": bank_b, "question_count": 4},
                ]
            ),
        )

        assert exam.question_count == 6
        assert exam.question_bank_id == bank_a
        assert exam.bank_configs == [ExamBankConfig(bank_a, 2), ExamBankConfig(bank_b, 4)]

    def test_rejects_count_greater_than_bank_size(self):
        owner_id = uuid4()
        bank_a = uuid4()
        banks = {bank_a: [_question(owner_id, "A0")]}
        exam_repo, bank_repo, question_repo = _use_case_repos(owner_id, banks)

        with pytest.raises(ValidationError):
            CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
                owner_id, _exam_data([{"question_bank_id": bank_a, "question_count": 2}])
            )

    def test_rejects_duplicated_bank(self):
        owner_id = uuid4()
        bank_a = uuid4()
        banks = {bank_a: [_question(owner_id, f"A{i}") for i in range(5)]}
        exam_repo, bank_repo, question_repo = _use_case_repos(owner_id, banks)

        with pytest.raises(ValidationError):
            CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(
                owner_id,
                _exam_data(
                    [
                        {"question_bank_id": bank_a, "question_count": 1},
                        {"question_bank_id": bank_a, "question_count": 1},
                    ]
                ),
            )

    def test_rejects_empty_bank_list(self):
        owner_id = uuid4()
        exam_repo, bank_repo, question_repo = _use_case_repos(owner_id, {})

        with pytest.raises(ValidationError):
            CreateExamUseCase(exam_repo, bank_repo, question_repo).execute(owner_id, _exam_data([]))


class TestUpdateExamMultiBank:
    def test_updates_bank_configs(self):
        owner_id = uuid4()
        bank_a, bank_b = uuid4(), uuid4()
        banks = {
            bank_a: [_question(owner_id, f"A{i}") for i in range(5)],
            bank_b: [_question(owner_id, f"B{i}") for i in range(5)],
        }
        exam_repo, bank_repo, question_repo = _use_case_repos(owner_id, banks)
        exam = _exam(owner_id, [ExamBankConfig(bank_a, 3)])
        exam_repo.get_by_id.return_value = exam
        attempt_repo = MagicMock()
        attempt_repo.list_by_exam.return_value = []

        updated = UpdateExamUseCase(exam_repo, bank_repo, question_repo, attempt_repo).execute(
            owner_id,
            exam.id,
            _exam_data(
                [
                    {"question_bank_id": bank_b, "question_count": 2},
                    {"question_bank_id": bank_a, "question_count": 1},
                ]
            ),
        )

        assert updated.question_count == 3
        assert updated.question_bank_id == bank_b
        assert updated.bank_configs == [ExamBankConfig(bank_b, 2), ExamBankConfig(bank_a, 1)]
