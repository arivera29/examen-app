import { Component, inject, OnInit } from '@angular/core';
import { DecimalPipe, NgTemplateOutlet } from '@angular/common';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatIconModule } from '@angular/material/icon';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { ApiService } from '../../../core/services/api.service';
import {
  ExamAnalytics,
  ExamAnswerCounts,
  ExamQuestionStat,
  ExamRankingRow,
} from '../../../core/models';

/** Segmento de una barra segmentada (un todo dividido en partes). */
export interface ChartSegment {
  key: string;
  label: string;
  value: number;
  /** Porcentaje del total (0–100). */
  share: number;
  colorVar: string;
  icon?: string;
}

export interface TooltipRow {
  label: string;
  value: string;
  colorVar?: string;
}

export interface ChartTooltip {
  x: number;
  y: number;
  title: string;
  rows: TooltipRow[];
}

export interface DiscriminationLevel {
  label: string;
  hint: string;
  tone: 'good' | 'warning' | 'critical' | 'neutral';
  icon: string;
}

/** Porcentaje mínimo de un segmento para rotular su valor dentro de la barra. */
const INLINE_LABEL_MIN_SHARE = 9;
const DEFAULT_QUESTIONS_VISIBLE = 10;

@Component({
  selector: 'app-exam-dashboard',
  standalone: true,
  imports: [
    DecimalPipe,
    NgTemplateOutlet,
    RouterLink,
    MatButtonModule,
    MatCardModule,
    MatIconModule,
    MatSnackBarModule,
    MatTooltipModule,
  ],
  templateUrl: './exam-dashboard.component.html',
  styleUrl: './exam-dashboard.component.scss',
})
export class ExamDashboardComponent implements OnInit {
  private readonly route = inject(ActivatedRoute);
  private readonly api = inject(ApiService);
  private readonly snackBar = inject(MatSnackBar);

  examId = '';
  data: ExamAnalytics | null = null;
  loading = false;

  showAllQuestions = false;
  expandedQuestionId: string | null = null;
  showDistributionTable = false;
  showTopicsTable = false;

  tooltip: ChartTooltip | null = null;

  readonly inlineLabelMinShare = INLINE_LABEL_MIN_SHARE;

  ngOnInit(): void {
    this.examId = this.route.snapshot.paramMap.get('id')!;
    this.load();
  }

  load(): void {
    this.loading = true;
    this.api.getExamAnalytics(this.examId).subscribe({
      next: (data) => {
        this.data = data;
        this.loading = false;
      },
      error: (err) => {
        this.loading = false;
        this.snackBar.open(err.error?.detail || 'Error al cargar las estadísticas', 'Cerrar', {
          duration: 4000,
        });
      },
    });
  }

  /** Nota de aprobación del examen expresada en % (viene de su configuración). */
  get passPercentage(): number {
    return this.data?.pass_percentage ?? 60;
  }

  // ---------- Resumen ----------

  get hasResults(): boolean {
    return (this.data?.summary.finished ?? 0) > 0;
  }

  get answerSegments(): ChartSegment[] {
    if (!this.data) return [];
    const b = this.data.answer_breakdown;
    const segments = this.segments([
      { key: 'correct', label: 'Correctas', value: b.correct, colorVar: '--viz-correct' },
      { key: 'incorrect', label: 'Incorrectas', value: b.incorrect, colorVar: '--viz-incorrect' },
      { key: 'unanswered', label: 'Sin responder', value: b.unanswered, colorVar: '--viz-unanswered' },
      { key: 'pending', label: 'Sin calificar', value: b.pending, colorVar: '--viz-pending' },
    ]);
    // "Sin calificar" solo aparece si hay preguntas abiertas pendientes.
    return segments.filter((s) => s.key !== 'pending' || s.value > 0);
  }

  get participationSegments(): ChartSegment[] {
    if (!this.data) return [];
    const s = this.data.summary;
    return this.segments([
      { key: 'finished', label: 'Finalizaron', value: s.finished, colorVar: '--viz-series-1' },
      { key: 'in_progress', label: 'En curso', value: s.in_progress, colorVar: '--viz-series-3' },
      { key: 'not_started', label: 'Sin iniciar', value: s.not_started, colorVar: '--viz-unanswered' },
    ]);
  }

  get integritySegments(): ChartSegment[] {
    if (!this.data) return [];
    const i = this.data.integrity;
    return this.segments([
      { key: 'low', label: 'Riesgo bajo', value: i.low, colorVar: '--viz-good', icon: 'check_circle' },
      { key: 'medium', label: 'Riesgo medio', value: i.medium, colorVar: '--viz-warning', icon: 'error' },
      { key: 'high', label: 'Riesgo alto', value: i.high, colorVar: '--viz-critical', icon: 'warning' },
    ]);
  }

  private segments(items: Omit<ChartSegment, 'share'>[]): ChartSegment[] {
    const total = items.reduce((sum, item) => sum + item.value, 0);
    return items.map((item) => ({
      ...item,
      share: total ? (item.value / total) * 100 : 0,
    }));
  }

  // ---------- Distribución de calificaciones ----------

  get distributionMax(): number {
    const max = Math.max(0, ...(this.data?.score_distribution ?? []).map((b) => b.count));
    return this.niceMax(max);
  }

  get distributionTicks(): number[] {
    return this.ticks(this.distributionMax);
  }

  columnHeight(count: number): number {
    const max = this.distributionMax;
    return max ? (count / max) * 100 : 0;
  }

  // ---------- Temáticas ----------

  isBelowThreshold(rate: number): boolean {
    return rate < this.passPercentage;
  }

  // ---------- Preguntas ----------

  get visibleQuestions(): ExamQuestionStat[] {
    const questions = this.data?.questions ?? [];
    return this.showAllQuestions ? questions : questions.slice(0, DEFAULT_QUESTIONS_VISIBLE);
  }

  get hiddenQuestionsCount(): number {
    return Math.max((this.data?.questions.length ?? 0) - DEFAULT_QUESTIONS_VISIBLE, 0);
  }

  questionSegments(stat: ExamAnswerCounts): ChartSegment[] {
    return this.segments([
      { key: 'correct', label: 'Correctas', value: stat.correct, colorVar: '--viz-correct' },
      { key: 'incorrect', label: 'Incorrectas', value: stat.incorrect, colorVar: '--viz-incorrect' },
      { key: 'unanswered', label: 'Sin responder', value: stat.unanswered, colorVar: '--viz-unanswered' },
      { key: 'pending', label: 'Sin calificar', value: stat.pending, colorVar: '--viz-pending' },
    ]).filter((segment) => segment.value > 0);
  }

  toggleQuestion(questionId: string): void {
    this.expandedQuestionId = this.expandedQuestionId === questionId ? null : questionId;
  }

  optionShare(stat: ExamQuestionStat, count: number): number {
    return stat.presented ? (count / stat.presented) * 100 : 0;
  }

  /** Interpretación clásica del índice de discriminación (grupo alto − grupo bajo). */
  discriminationLevel(value: number | null): DiscriminationLevel {
    if (value === null) {
      return {
        label: 'N/D',
        hint: 'Se necesitan al menos 4 participantes para calcularlo',
        tone: 'neutral',
        icon: 'remove',
      };
    }
    if (value >= 0.3) {
      return {
        label: 'Buena',
        hint: 'Distingue bien entre estudiantes de alto y bajo desempeño',
        tone: 'good',
        icon: 'check_circle',
      };
    }
    if (value >= 0.2) {
      return {
        label: 'Aceptable',
        hint: 'Distingue moderadamente; puede mejorarse',
        tone: 'warning',
        icon: 'error',
      };
    }
    if (value >= 0) {
      return {
        label: 'Baja',
        hint: 'Casi no distingue entre grupos; revise redacción o dificultad',
        tone: 'warning',
        icon: 'error',
      };
    }
    return {
      label: 'Negativa',
      hint: 'La aciertan más los de bajo desempeño: revise la clave o la redacción',
      tone: 'critical',
      icon: 'warning',
    };
  }

  // ---------- Ranking ----------

  rankingTrack(row: ExamRankingRow): string {
    return row.attempt_id;
  }

  fraudLevel(score: number): { label: string; tone: 'good' | 'warning' | 'critical'; icon: string } {
    const integrity = this.data?.integrity;
    const high = integrity?.high_threshold ?? 0.5;
    const medium = integrity?.medium_threshold ?? 0.2;
    if (score > high) return { label: 'Alto', tone: 'critical', icon: 'warning' };
    if (score >= medium) return { label: 'Medio', tone: 'warning', icon: 'error' };
    return { label: 'Bajo', tone: 'good', icon: 'check_circle' };
  }

  // ---------- Tooltip ----------

  showTooltip(event: MouseEvent | FocusEvent, title: string, rows: TooltipRow[]): void {
    let x: number;
    let y: number;
    if (event instanceof MouseEvent && event.type !== 'focus') {
      x = event.clientX;
      y = event.clientY;
    } else {
      const rect = (event.target as HTMLElement).getBoundingClientRect();
      x = rect.left + rect.width / 2;
      y = rect.top;
    }
    this.tooltip = { x, y, title, rows };
  }

  moveTooltip(event: MouseEvent): void {
    if (!this.tooltip) return;
    this.tooltip = { ...this.tooltip, x: event.clientX, y: event.clientY };
  }

  hideTooltip(): void {
    this.tooltip = null;
  }

  segmentTooltipRows(segment: ChartSegment, unit = ''): TooltipRow[] {
    return [
      {
        label: segment.label,
        value: `${segment.value}${unit} · ${this.formatPercent(segment.share)}`,
        colorVar: segment.colorVar,
      },
    ];
  }

  countsTooltipRows(stat: ExamAnswerCounts): TooltipRow[] {
    return this.questionSegments(stat).map((segment) => ({
      label: segment.label,
      value: `${segment.value} · ${this.formatPercent(segment.share)}`,
      colorVar: segment.colorVar,
    }));
  }

  // ---------- Formato ----------

  formatPercent(value: number | null | undefined, digits = 0): string {
    if (value === null || value === undefined) return '—';
    return `${value.toLocaleString('es-CO', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    })} %`;
  }

  formatDuration(seconds: number | null | undefined): string {
    if (seconds === null || seconds === undefined) return '—';
    const total = Math.round(seconds);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hours) return `${hours} h ${minutes} min`;
    if (minutes) return secs ? `${minutes} min ${secs} s` : `${minutes} min`;
    return `${secs} s`;
  }

  questionTypeLabel(type: string | null): string {
    const labels: Record<string, string> = {
      single_choice: 'Única respuesta',
      multiple_choice: 'Múltiple respuesta',
      true_false: 'Verdadero/Falso',
      open: 'Abierta',
    };
    return type ? labels[type] || type : '';
  }

  /** Máximo "redondo" del eje para conteos pequeños (1, 2, 5, 10, 20, 50…). */
  private niceMax(value: number): number {
    if (value <= 0) return 1;
    const magnitude = Math.pow(10, Math.floor(Math.log10(value)));
    for (const step of [1, 2, 5, 10]) {
      if (value <= step * magnitude) return step * magnitude;
    }
    return 10 * magnitude;
  }

  private ticks(max: number): number[] {
    // niceMax devuelve 1·2·5 × 10ⁿ: con 5 divisiones los ticks quedan enteros.
    const count = max <= 5 ? max : 5;
    const step = max / count;
    return Array.from({ length: count + 1 }, (_, i) => Math.round(i * step * 100) / 100);
  }
}
