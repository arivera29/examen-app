"""Estadísticas grupales del examen (dashboard del docente)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.application.exam_analytics import NO_TOPIC_LABEL, build_exam_analytics
from app.application.use_cases import GetExamAnalyticsUseCase, NotFoundError
from app.domain.entities import (
    Answer,
    Exam,
    ExamAttempt,
    ExamInvitation,
    ExamQuestionConfig,
    ProctoringEvent,
    Question,
    QuestionOption,
)
from app.domain.enums import AttemptStatus, ExamMode, ProctoringEventType, QuestionType

NOW = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)


def _question(topic_name=None, question_type=QuestionType.SINGLE_CHOICE) -> Question:
    options = []
    if question_type != QuestionType.OPEN:
        options = [
            QuestionOption(text="Correcta", is_correct=True, order=0),
            QuestionOption(text="Distractor", is_correct=False, order=1),
        ]
    return Question(
        text=f"Pregunta {topic_name or 'libre'}",
        question_type=question_type,
        time_seconds=60,
        owner_id=uuid4(),
        topic_id=uuid4() if topic_name else None,
        topic_name=topic_name,
        options=options,
    )


class _Scenario:
    """4 preguntas (2 de Álgebra, 1 de Geometría, 1 sin temática), 10 pts cada una."""

    def __init__(self):
        self.owner_id = uuid4()
        algebra_a = _question("Álgebra")
        algebra_b = _question("Álgebra")
        algebra_b.topic_id = algebra_a.topic_id
        self.questions = [algebra_a, algebra_b, _question("Geometría"), _question(None)]
        self.exam = Exam(
            title="Parcial",
            description="",
            owner_id=self.owner_id,
            question_bank_id=uuid4(),
            mode=ExamMode.REAL,
            total_score=40,
            question_count=4,
            closes_at=NOW + timedelta(days=1),
            random_selection=True,
            max_attempts=2,
        )
        self.invitations: list[ExamInvitation] = []
        self.attempts: list[ExamAttempt] = []
        self.answers: dict = {}
        self.events: dict = {}

    def add_invitee(self, email, name, results, *, status=AttemptStatus.SUBMITTED,
                    minutes=20, attempt_number=1, fraud=None, invitation=None):
        """results: lista por pregunta con True/False/None('sin responder')."""
        invitation = invitation or ExamInvitation(exam_id=self.exam.id, invitee_email=email)
        if invitation not in self.invitations:
            self.invitations.append(invitation)
        attempt = ExamAttempt(
            invitation_id=invitation.id,
            exam_id=self.exam.id,
            status=status,
            attempt_number=attempt_number,
            invitee_full_name=name,
            started_at=NOW,
            submitted_at=NOW + timedelta(minutes=minutes) if status != AttemptStatus.IN_PROGRESS else None,
            question_configs=[
                ExamQuestionConfig(question_id=q.id, order=i, points=10, time_seconds=60)
                for i, q in enumerate(self.questions)
            ],
        )
        self.attempts.append(attempt)
        answers = []
        for question, result in zip(self.questions, results):
            if result is None:
                continue
            option = question.options[0 if result else 1]
            answers.append(
                Answer(
                    attempt_id=attempt.id,
                    question_id=question.id,
                    selected_option_ids=[option.id],
                    is_correct=result,
                    points_earned=10 if result else 0,
                )
            )
        self.answers[attempt.id] = answers
        if fraud is not None:
            self.events[attempt.id] = [
                ProctoringEvent(
                    attempt_id=attempt.id,
                    event_type=ProctoringEventType.TAB_SWITCH,
                    confidence=fraud,
                )
            ]
        return invitation, attempt

    def build(self, passing_score=None):
        if passing_score is not None:
            self.exam.passing_score = passing_score
        return build_exam_analytics(
            self.exam,
            self.invitations,
            self.attempts,
            self.answers,
            self.events,
            {q.id: q for q in self.questions},
        )


@pytest.fixture
def scenario():
    s = _Scenario()
    s.add_invitee("ana@test.com", "Ana", [True, True, True, True], minutes=15)          # 100 %
    s.add_invitee("beto@test.com", "Beto", [True, True, False, True], minutes=25, fraud=0.8)  # 75 %
    s.add_invitee("caro@test.com", "Caro", [True, False, False, None], minutes=30)      # 25 %
    s.add_invitee("dani@test.com", "Dani", [True, True, True, False], minutes=10)       # 75 %
    s.invitations.append(ExamInvitation(exam_id=s.exam.id, invitee_email="eva@test.com"))
    s.add_invitee("fer@test.com", "Fer", [], status=AttemptStatus.IN_PROGRESS)
    return s


class TestSummary:
    def test_participation_and_scores(self, scenario):
        data = scenario.build()
        summary = data["summary"]
        assert summary["invited"] == 6
        assert summary["started"] == 5
        assert summary["finished"] == 4
        assert summary["in_progress"] == 1
        assert summary["not_started"] == 1
        assert summary["participation_rate"] == pytest.approx(66.7)
        assert summary["average_percentage"] == pytest.approx(68.8, abs=0.1)
        assert summary["median_percentage"] == pytest.approx(75.0)
        assert summary["highest_percentage"] == 100.0
        assert summary["lowest_percentage"] == 25.0
        assert summary["pass_count"] == 3
        assert summary["fail_count"] == 1
        assert summary["pass_rate"] == 75.0
        assert summary["average_duration_seconds"] == 20 * 60

    def test_uses_exam_passing_score(self, scenario):
        data = scenario.build(passing_score=32)
        assert data["passing_score"] == 32
        assert data["pass_percentage"] == 80.0
        assert data["summary"]["pass_count"] == 1
        assert [row["passed"] for row in data["ranking"]] == [True, False, False, False]

    def test_passing_score_is_inclusive(self, scenario):
        # Beto y Dani tienen exactamente 30 de 40.
        assert scenario.build(passing_score=30)["summary"]["pass_count"] == 3

    def test_defaults_to_60_percent_without_passing_score(self, scenario):
        data = scenario.build()
        assert data["passing_score"] == 24.0
        assert data["pass_percentage"] == 60.0

    def test_answer_breakdown(self, scenario):
        breakdown = scenario.build()["answer_breakdown"]
        assert breakdown == {"correct": 11, "incorrect": 4, "unanswered": 1, "pending": 0}


class TestDistribution:
    def test_buckets_cover_all_participants(self, scenario):
        buckets = scenario.build()["score_distribution"]
        assert len(buckets) == 10
        assert sum(b["count"] for b in buckets) == 4
        by_label = {b["label"]: b["count"] for b in buckets}
        assert by_label["90–100"] == 1  # 100 % cae en el último tramo
        assert by_label["70–80"] == 2
        assert by_label["20–30"] == 1


class TestTopics:
    def test_topic_scores(self, scenario):
        topics = {t["topic_name"]: t for t in scenario.build()["topics"]}
        assert set(topics) == {"Álgebra", "Geometría", NO_TOPIC_LABEL}
        algebra = topics["Álgebra"]
        assert algebra["question_count"] == 2
        assert algebra["presented"] == 8
        assert algebra["correct"] == 7
        assert algebra["score_rate"] == pytest.approx(87.5)
        assert topics["Geometría"]["score_rate"] == 50.0

    def test_sorted_weakest_first(self, scenario):
        topics = scenario.build()["topics"]
        rates = [t["score_rate"] for t in topics]
        assert rates == sorted(rates)


class TestQuestions:
    def test_hardest_first_with_distractors(self, scenario):
        questions = scenario.build()["questions"]
        assert questions[0]["topic_name"] == "Geometría"
        assert questions[0]["correct_rate"] == 50.0
        distractor = next(o for o in questions[0]["options"] if not o["is_correct"])
        assert distractor["count"] == 2

    def test_discrimination_index(self, scenario):
        questions = {q["topic_name"]: q for q in scenario.build()["questions"]}
        # Grupo alto = Ana (100 %), grupo bajo = Caro (25 %).
        assert questions["Geometría"]["discrimination"] == 1.0

    def test_discrimination_needs_enough_participants(self):
        s = _Scenario()
        s.add_invitee("a@test.com", "A", [True, True, True, True])
        assert all(q["discrimination"] is None for q in s.build()["questions"])

    def test_pending_open_answers_excluded_from_rate(self):
        s = _Scenario()
        s.questions = [_question("Ensayo", QuestionType.OPEN)]
        s.exam.question_count = 1
        _, attempt = s.add_invitee("a@test.com", "A", [])
        s.answers[attempt.id] = [
            Answer(attempt_id=attempt.id, question_id=s.questions[0].id, open_text="Mi respuesta")
        ]
        data = s.build()
        assert data["answer_breakdown"]["pending"] == 1
        assert data["questions"][0]["correct_rate"] == 0.0
        assert data["questions"][0]["options"] == []


class TestRanking:
    def test_ties_share_position_and_faster_first(self, scenario):
        ranking = scenario.build()["ranking"]
        assert [r["invitee_full_name"] for r in ranking] == ["Ana", "Dani", "Beto", "Caro"]
        assert [r["position"] for r in ranking] == [1, 2, 2, 4]
        assert ranking[-1]["passed"] is False

    def test_uses_final_attempt_only(self):
        s = _Scenario()
        invitation, _ = s.add_invitee("a@test.com", "A", [False, False, False, False])
        s.add_invitee("a@test.com", "A", [True, True, False, False], attempt_number=2,
                      invitation=invitation)
        data = s.build()
        assert data["summary"]["finished"] == 1
        assert data["ranking"][0]["percentage"] == 50.0
        assert data["ranking"][0]["attempt_number"] == 2


class TestIntegrity:
    def test_risk_levels(self, scenario):
        integrity = scenario.build()["integrity"]
        assert integrity["high"] == 1
        assert integrity["low"] == 3
        assert integrity["events_total"] == 1


class TestEmptyExam:
    def test_no_attempts(self):
        s = _Scenario()
        s.invitations.append(ExamInvitation(exam_id=s.exam.id, invitee_email="a@test.com"))
        data = s.build()
        assert data["summary"]["finished"] == 0
        assert data["summary"]["average_percentage"] is None
        assert data["ranking"] == []
        assert data["topics"] == []


class TestUseCase:
    def _use_case(self, scenario):
        exam_repo = MagicMock()
        exam_repo.get_by_id.return_value = scenario.exam
        attempt_repo = MagicMock()
        attempt_repo.list_by_exam.return_value = scenario.attempts
        invitation_repo = MagicMock()
        invitation_repo.list_by_exam.return_value = scenario.invitations
        answer_repo = MagicMock()
        answer_repo.get_by_attempt.side_effect = lambda attempt_id: scenario.answers.get(attempt_id, [])
        proctoring_repo = MagicMock()
        proctoring_repo.list_by_attempt.side_effect = lambda attempt_id: scenario.events.get(attempt_id, [])
        question_repo = MagicMock()
        question_repo.list_by_ids.return_value = scenario.questions
        return GetExamAnalyticsUseCase(
            exam_repo, attempt_repo, invitation_repo, answer_repo, proctoring_repo, question_repo
        )

    def test_executes_for_owner(self, scenario):
        data = self._use_case(scenario).execute(scenario.owner_id, scenario.exam.id)
        assert data["summary"]["finished"] == 4
        assert data["pass_percentage"] == 60.0

    def test_rejects_other_owner(self, scenario):
        with pytest.raises(NotFoundError):
            self._use_case(scenario).execute(uuid4(), scenario.exam.id)

    def test_uses_exam_configuration(self, scenario):
        scenario.exam.passing_score = 20
        data = self._use_case(scenario).execute(scenario.owner_id, scenario.exam.id)
        assert data["pass_percentage"] == 50.0
        assert data["summary"]["pass_count"] == 3
