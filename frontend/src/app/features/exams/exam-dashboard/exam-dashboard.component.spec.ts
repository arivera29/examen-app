import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideNoopAnimations } from '@angular/platform-browser/animations';
import { ActivatedRoute, convertToParamMap, provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { ApiService } from '../../../core/services/api.service';
import { ExamAnalytics } from '../../../core/models';
import { ExamDashboardComponent } from './exam-dashboard.component';

export function buildAnalyticsFixture(): ExamAnalytics {
  return {
    exam_id: 'exam-1',
    exam_title: 'Parcial de matemáticas',
    total_score: 40,
    question_count: 4,
    passing_score: 24,
    pass_percentage: 60,
    generated_at: '2026-12-02T10:00:00Z',
    summary: {
      invited: 6,
      started: 5,
      finished: 4,
      in_progress: 1,
      not_started: 1,
      participation_rate: 66.7,
      average_score: 27.5,
      average_percentage: 68.8,
      median_percentage: 75,
      std_dev_percentage: 27.2,
      highest_percentage: 100,
      lowest_percentage: 25,
      pass_count: 3,
      fail_count: 1,
      pass_rate: 75,
      average_duration_seconds: 1200,
    },
    answer_breakdown: { correct: 11, incorrect: 4, unanswered: 1, pending: 0 },
    score_distribution: Array.from({ length: 10 }, (_, i) => ({
      label: `${i * 10}–${i * 10 + 10}`,
      min: i * 10,
      max: i * 10 + 10,
      count: i === 2 ? 1 : i === 7 ? 2 : i === 9 ? 1 : 0,
    })),
    topics: [
      {
        topic_id: 't2', topic_name: 'Geometría', question_count: 1, presented: 4,
        correct: 2, incorrect: 2, unanswered: 0, pending: 0, correct_rate: 50,
        points_earned: 20, points_possible: 40, score_rate: 50,
      },
      {
        topic_id: 't1', topic_name: 'Álgebra', question_count: 2, presented: 8,
        correct: 7, incorrect: 1, unanswered: 0, pending: 0, correct_rate: 87.5,
        points_earned: 70, points_possible: 80, score_rate: 87.5,
      },
    ],
    questions: Array.from({ length: 12 }, (_, i) => ({
      question_id: `q${i}`,
      text: `Pregunta ${i}`,
      question_type: 'single_choice',
      topic_name: 'Álgebra',
      presented: 4,
      correct: 2,
      incorrect: 1,
      unanswered: 1,
      pending: 0,
      correct_rate: 50,
      discrimination: i === 0 ? -0.5 : i === 1 ? null : 0.4,
      options: [
        { option_id: 'a', text: 'Correcta', is_correct: true, count: 2 },
        { option_id: 'b', text: 'Distractor', is_correct: false, count: 1 },
      ],
    })),
    ranking: [
      {
        position: 1, attempt_id: 'a1', attempt_number: 1, invitee_full_name: 'Ana',
        invitee_email: 'ana@test.com', score: 40, percentage: 100, passed: true,
        correct: 4, incorrect: 0, unanswered: 0, pending: 0, duration_seconds: 900,
        fraud_score: 0, status: 'submitted',
      },
      {
        position: 2, attempt_id: 'a2', attempt_number: 1, invitee_full_name: 'Caro',
        invitee_email: 'caro@test.com', score: 10, percentage: 25, passed: false,
        correct: 1, incorrect: 2, unanswered: 1, pending: 0, duration_seconds: 1800,
        fraud_score: 0.8, status: 'submitted',
      },
    ],
    integrity: {
      low: 3, medium: 0, high: 1, events_total: 1, medium_threshold: 0.2, high_threshold: 0.5,
    },
  };
}

describe('ExamDashboardComponent', () => {
  let fixture: ComponentFixture<ExamDashboardComponent>;
  let component: ExamDashboardComponent;
  let api: jasmine.SpyObj<ApiService>;

  beforeEach(async () => {
    api = jasmine.createSpyObj<ApiService>('ApiService', ['getExamAnalytics']);
    api.getExamAnalytics.and.returnValue(of(buildAnalyticsFixture()));

    await TestBed.configureTestingModule({
      imports: [ExamDashboardComponent],
      providers: [
        provideNoopAnimations(),
        provideRouter([]),
        { provide: ApiService, useValue: api },
        {
          provide: ActivatedRoute,
          useValue: { snapshot: { paramMap: convertToParamMap({ id: 'exam-1' }) } },
        },
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(ExamDashboardComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  function text(): string {
    return (fixture.nativeElement as HTMLElement).textContent ?? '';
  }

  it('carga las estadísticas y muestra la nota de aprobación del examen', () => {
    expect(api.getExamAnalytics).toHaveBeenCalledWith('exam-1');
    expect(component.passPercentage).toBe(60);
    expect(text()).toContain('Nota para aprobar');
    expect(text()).toContain('24');
    expect(text()).toContain('Parcial de matemáticas');
    expect(text()).toContain('Calificación por temática');
    expect(text()).toContain('Ranking del grupo');
  });

  it('calcula los segmentos de respuestas y oculta "sin calificar" cuando no hay', () => {
    const segments = component.answerSegments;
    expect(segments.map((s) => s.key)).toEqual(['correct', 'incorrect', 'unanswered']);
    expect(segments[0].share).toBeCloseTo(68.75, 1);
  });

  it('marca las temáticas por debajo del umbral', () => {
    expect(text()).toContain('Bajo el umbral');
    expect(component.isBelowThreshold(50)).toBeTrue();
    expect(component.isBelowThreshold(87.5)).toBeFalse();
  });

  it('muestra 10 preguntas y permite ver el resto', () => {
    expect(component.visibleQuestions.length).toBe(10);
    expect(component.hiddenQuestionsCount).toBe(2);
    component.showAllQuestions = true;
    expect(component.visibleQuestions.length).toBe(12);
  });

  it('interpreta el índice de discriminación', () => {
    expect(component.discriminationLevel(0.4).label).toBe('Buena');
    expect(component.discriminationLevel(0.25).label).toBe('Aceptable');
    expect(component.discriminationLevel(0.1).label).toBe('Baja');
    expect(component.discriminationLevel(-0.2).label).toBe('Negativa');
    expect(component.discriminationLevel(null).label).toBe('N/D');
  });

  it('despliega las opciones elegidas al abrir una pregunta', () => {
    component.toggleQuestion('q0');
    fixture.detectChanges();
    expect(text()).toContain('Opciones elegidas');
    expect(text()).toContain('Distractor');
  });

  it('enlaza a la edición del examen para cambiar la nota de aprobación', () => {
    const link = (fixture.nativeElement as HTMLElement).querySelector('.passing-info a');
    expect(link?.getAttribute('href')).toContain('/dashboard/exams?edit=exam-1');
  });

  it('usa ticks enteros en el eje de la distribución', () => {
    expect(component.distributionMax).toBe(2);
    expect(component.distributionTicks).toEqual([0, 1, 2]);
  });

  it('formatea duraciones', () => {
    expect(component.formatDuration(1200)).toBe('20 min');
    expect(component.formatDuration(3725)).toBe('1 h 2 min');
    expect(component.formatDuration(null)).toBe('—');
  });
});
