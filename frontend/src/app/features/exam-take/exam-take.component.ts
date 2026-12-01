import {
  afterNextRender,
  Component,
  ElementRef,
  inject,
  Injector,
  OnDestroy,
  OnInit,
  ViewChild,
} from '@angular/core';
import { ActivatedRoute } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { FormsModule } from '@angular/forms';
import { firstValueFrom } from 'rxjs';
import { MatCardModule } from '@angular/material/card';
import { MatButtonModule } from '@angular/material/button';
import { MatRadioModule } from '@angular/material/radio';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatProgressBarModule } from '@angular/material/progress-bar';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatIconModule } from '@angular/material/icon';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { ApiService } from '../../core/services/api.service';
import { ExamSession, Question, SavedAnswer } from '../../core/models';
import { ExamIntegrityService } from './exam-integrity.service';
import { ExamLockdownService } from './exam-lockdown.service';
import { MarkdownContentComponent } from '../../shared/markdown/markdown-content.component';

@Component({
  selector: 'app-exam-take',
  standalone: true,
  imports: [
    FormsModule,
    MatCardModule,
    MatButtonModule,
    MatRadioModule,
    MatCheckboxModule,
    MatProgressBarModule,
    MatSnackBarModule,
    MatIconModule,
    MatFormFieldModule,
    MatInputModule,
    MarkdownContentComponent,
  ],
  templateUrl: './exam-take.component.html',
  styleUrl: './exam-take.component.scss',
})
export class ExamTakeComponent implements OnInit, OnDestroy {
  @ViewChild('setupVideo') setupVideo?: ElementRef<HTMLVideoElement>;
  @ViewChild('examVideo') examVideo?: ElementRef<HTMLVideoElement>;
  @ViewChild('canvasElement') canvasElement?: ElementRef<HTMLCanvasElement>;

  private readonly route = inject(ActivatedRoute);
  private readonly api = inject(ApiService);
  private readonly snackBar = inject(MatSnackBar);
  private readonly injector = inject(Injector);
  private readonly examLockdown = inject(ExamLockdownService);
  private readonly examIntegrity = inject(ExamIntegrityService);

  token = '';
  inviteeFullName = '';
  inviteeEmail = '';
  session: ExamSession | null = null;
  currentIndex = 0;
  remainingSeconds = 0;
  questionRemainingSeconds = 0;
  cameraReady = false;
  examStarted = false;
  examFinished = false;
  examBlocked = false;
  blockMessage = '';
  finalScore: number | null = null;
  maxAttempts = 1;
  attemptsRemaining = 1;
  attemptPolicy: 'flexible' | 'sequential' = 'flexible';
  canStartNewAttempt = false;
  canFinishEarly = false;
  requiresNextAttempt = false;
  currentAttemptNumber: number | null = null;
  examTotalScore: number | null = null;
  examFinalized = false;
  requireAttemptVideo = false;
  requireCamera = true;
  isSubmitting = false;
  isRecordingVideo = false;
  pendingResume = false;
  examTerminatedForViolation = false;
  decisionSecondsRemaining: number | null = null;
  attemptCooldownEnabled = false;
  attemptCooldownSeconds = 0;
  attemptCooldownRemaining: number | null = null;
  private preparingNewAttempt = false;
  private sessionInfoLoadGeneration = 0;
  private refreshAttemptOptionsGeneration = 0;
  private tabViolationHandled = false;

  get isPreparingNextAttempt(): boolean {
    return this.preparingNewAttempt;
  }

  private get preparingStorageKey(): string {
    return `exam-preparing:${this.token}`;
  }

  answers: Record<string, string[]> = {};
  openAnswers: Record<string, string> = {};
  lockedQuestionIds = new Set<string>();

  private timerInterval?: ReturnType<typeof setInterval>;
  private questionTimerInterval?: ReturnType<typeof setInterval>;
  private decisionTimerInterval?: ReturnType<typeof setInterval>;
  private cooldownTimerInterval?: ReturnType<typeof setInterval>;
  private proctoringInterval?: ReturnType<typeof setInterval>;
  private mediaStream?: MediaStream;
  private mediaRecorder?: MediaRecorder;
  private recordedVideoChunks: Blob[] = [];
  private readonly progressSnapshotCount = 5;
  private readonly maxVideoUploadAttempts = 3;
  private snapshotQuestionIndices = new Set<number>();
  private capturedSnapshotQuestions = new Set<number>();

  ngOnInit(): void {
    this.token = this.route.snapshot.paramMap.get('token')!;
    this.restorePreparingState();
    this.loadSessionInfo();
    document.addEventListener('visibilitychange', this.onVisibilityChange);
  }

  private restorePreparingState(): void {
    if (sessionStorage.getItem(this.preparingStorageKey) !== '1') {
      return;
    }

    this.preparingNewAttempt = true;
    this.examFinished = false;
    this.examStarted = false;
    this.pendingResume = false;
    this.stopDecisionTimer();
    this.decisionSecondsRemaining = null;
  }

  private persistPreparingState(): void {
    sessionStorage.setItem(this.preparingStorageKey, '1');
  }

  private clearPreparingState(): void {
    this.preparingNewAttempt = false;
    sessionStorage.removeItem(this.preparingStorageKey);
  }

  private loadSessionInfo(): void {
    const generation = ++this.sessionInfoLoadGeneration;
    this.api.getExamSessionInfo(this.token).subscribe({
      next: (info) => {
        if (generation !== this.sessionInfoLoadGeneration) {
          return;
        }

        this.inviteeEmail = String(info['invitee_email'] ?? '');
        const savedName = String(info['invitee_full_name'] ?? '').trim();
        if (savedName) {
          this.inviteeFullName = savedName;
        }
        this.maxAttempts = Number(info['max_attempts'] ?? 1);
        this.attemptsRemaining = Number(info['attempts_remaining'] ?? 0);
        this.examTotalScore = info['exam_total_score'] != null
          ? Number(info['exam_total_score'])
          : null;
        this.attemptPolicy =
          info['attempt_policy'] === 'sequential' ? 'sequential' : 'flexible';
        this.canStartNewAttempt = Boolean(info['can_start_new_attempt']);
        this.canFinishEarly = Boolean(info['can_finish_early']);
        this.requiresNextAttempt = Boolean(info['requires_next_attempt']);
        this.requireAttemptVideo = Boolean(info['require_attempt_video']);
        this.requireCamera = info['require_camera'] !== false;
        this.currentAttemptNumber = info['current_attempt_number']
          ? Number(info['current_attempt_number'])
          : null;

        if (this.preparingNewAttempt) {
          this.examFinished = false;
          this.examStarted = false;
          this.examBlocked = false;
          this.pendingResume = false;
          this.stopDecisionTimer();
          this.decisionSecondsRemaining = null;
          this.syncAttemptCooldown(info);
          return;
        }

        this.examFinalized = Boolean(info['exam_finalized']);

        if (info['exam_not_yet_open']) {
          this.examBlocked = true;
          const startsAt = info['starts_at']
            ? new Date(String(info['starts_at'])).toLocaleString()
            : '';
          this.blockMessage = startsAt
            ? `El examen aún no está disponible. Podrás ingresar a partir del ${startsAt}.`
            : 'El examen aún no está disponible. Espere a la fecha de inicio.';
          return;
        }

        if (info['exam_window_closed'] && !info['exam_finalized'] && !info['has_in_progress_attempt']) {
          this.examBlocked = true;
          const closesAt = info['closes_at']
            ? new Date(String(info['closes_at'])).toLocaleString()
            : '';
          this.blockMessage = closesAt
            ? `El examen ya cerró el ${closesAt}.`
            : 'El examen ya cerró.';
          return;
        }

        if (info['terminated_for_violation']) {
          this.examTerminatedForViolation = true;
          this.examFinished = true;
          this.examFinalized = true;
          this.examBlocked = false;
          this.canStartNewAttempt = false;
          this.canFinishEarly = false;
          if (info['final_score'] != null) {
            this.finalScore = Number(info['final_score']);
          }
        } else if (info['exam_finalized']) {
          this.examFinished = true;
          this.examBlocked = false;
          this.canStartNewAttempt = false;
          this.canFinishEarly = false;
          if (info['final_score'] != null) {
            this.finalScore = Number(info['final_score']);
          }
          this.stopDecisionTimer();
        } else if (this.applyPendingDecisionState(info)) {
          // Pantalla de elección tras completar un intento (incluye recarga de página).
        } else if (info['email_already_completed']) {
          this.examBlocked = true;
          this.blockMessage = 'Agotó los intentos disponibles para este examen.';
        } else if (info['email_in_progress'] && info['attempt_status'] !== 'in_progress') {
          this.examBlocked = true;
          this.blockMessage =
            'Este correo ya tiene un examen en progreso. Use el enlace original para continuar.';
        } else if (
          info['attempt_status'] === 'in_progress' ||
          Boolean(info['has_in_progress_attempt'])
        ) {
          this.pendingResume = true;
        }

        this.syncAttemptCooldown(info);
      },
    });
  }

  prepareAnotherAttempt(): void {
    this.sessionInfoLoadGeneration += 1;
    this.refreshAttemptOptionsGeneration += 1;
    this.stopDecisionTimer();
    this.decisionSecondsRemaining = null;
    this.preparingNewAttempt = true;
    this.persistPreparingState();
    this.examFinished = false;
    this.examStarted = false;
    this.pendingResume = false;
    this.session = null;
    this.currentIndex = 0;
    this.finalScore = null;
    this.answers = {};
    this.openAnswers = {};
    this.lockedQuestionIds.clear();
    this.cameraReady = false;
    this.stopCamera();
    this.mediaStream = undefined;
    this.resetSnapshotPlan();
    this.stopVideoRecording(false);

    if (this.currentAttemptNumber != null && this.canStartNewAttempt) {
      this.currentAttemptNumber += 1;
    }

    this.api.prepareNextAttempt(this.token).subscribe({
      error: (err) => {
        const detail = err.error?.detail;
        const message =
          typeof detail === 'string'
            ? detail
            : 'No se pudo pausar el temporizador, pero puedes iniciar el siguiente intento.';
        this.snackBar.open(message, 'Cerrar', { duration: 5000 });
      },
    });
  }

  cancelPrepareAnotherAttempt(): void {
    this.sessionInfoLoadGeneration += 1;
    this.clearPreparingState();
    this.stopDecisionTimer();
    this.decisionSecondsRemaining = null;
    this.cameraReady = false;
    this.stopCamera();
    this.mediaStream = undefined;
    this.loadSessionInfo();
  }

  finishExamEarly(auto = false): void {
    this.stopDecisionTimer();
    this.api.finishExamSession(this.token).subscribe({
      next: (result) => {
        this.examFinalized = true;
        this.examFinished = true;
        this.canStartNewAttempt = false;
        this.canFinishEarly = false;
        this.decisionSecondsRemaining = null;
        if (result.final_score != null) {
          this.finalScore = result.final_score;
        }
        const message = auto
          ? 'El examen se cerró automáticamente por inactividad'
          : 'Examen finalizado con la calificación del último intento';
        this.snackBar.open(message, 'OK', {
          duration: 5000,
        });
      },
      error: (err) => {
        this.snackBar.open(err.error?.detail || 'No se pudo finalizar el examen', 'Cerrar', {
          duration: 5000,
        });
      },
    });
  }

  get displayTotalScore(): number | null {
    return this.session?.exam.total_score ?? this.examTotalScore;
  }

  formatDecisionTime(): string {
    return this.formatSeconds(this.decisionSecondsRemaining ?? 0);
  }

  formatCooldownTime(): string {
    return this.formatSeconds(this.attemptCooldownRemaining ?? 0);
  }

  get isAttemptCooldownActive(): boolean {
    return (this.attemptCooldownRemaining ?? 0) > 0;
  }

  private formatSeconds(total: number): string {
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    return `${minutes}:${seconds.toString().padStart(2, '0')}`;
  }

  ngOnDestroy(): void {
    this.examLockdown.disable();
    this.examIntegrity.stop();
    this.resetSnapshotPlan();
    this.stopVideoRecording(false);
    this.stopTimer();
    this.stopQuestionTimer();
    this.stopDecisionTimer();
    this.stopCooldownTimer();
    this.stopProctoring();
    this.stopCamera();
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
  }

  private onVisibilityChange = (): void => {
    // Solo anular cuando la pestaña/página deja de ser visible.
    // No usar window.blur: notificaciones u otras apps pueden quitar el foco
    // sin ocultar el examen y no deben cerrarlo.
    if (document.hidden) {
      void this.handleTabSwitchViolation();
    }
  };

  private async handleTabSwitchViolation(): Promise<void> {
    if (
      this.tabViolationHandled ||
      !this.examStarted ||
      this.examFinished ||
      !this.session
    ) {
      return;
    }

    this.tabViolationHandled = true;
    this.stopTimer();
    this.stopQuestionTimer();
    this.stopProctoring();
    this.examIntegrity.stop();
    this.examLockdown.disable();

    try {
      await this.saveCurrentAnswerAsync();
      const result = await firstValueFrom(this.api.reportTabSwitchViolation(this.token));
      await this.completeViolationTermination(result);
    } catch (err: unknown) {
      const recovered = await this.tryRecoverViolationState();
      if (!recovered) {
        this.snackBar.open(this.extractErrorMessage(err), 'Cerrar', { duration: 5000 });
      }
    }
  }

  private async completeViolationTermination(result: {
    final_score: number | null;
    message: string;
  }): Promise<void> {
    this.examTerminatedForViolation = true;
    this.examFinalized = true;
    this.canStartNewAttempt = false;
    this.canFinishEarly = false;
    await this.completeExamSubmission(result.final_score);
    this.snackBar.open(result.message, 'OK', { duration: 6000 });
  }

  private async tryRecoverViolationState(): Promise<boolean> {
    try {
      const info = await firstValueFrom(this.api.getExamSessionInfo(this.token));
      if (!info['terminated_for_violation']) {
        return false;
      }
      const score = info['final_score'] != null ? Number(info['final_score']) : this.finalScore;
      await this.completeViolationTermination({
        final_score: score,
        message:
          'El examen fue cerrado por cambiar de pestaña o por ocultar/minimizar la página. No podrás realizar más intentos.',
      });
      return true;
    } catch {
      return false;
    }
  }

  async enableCamera(): Promise<void> {
    try {
      this.mediaStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'user' },
        audio: false,
      });
      this.cameraReady = true;
      this.scheduleAttachStream('setup');
    } catch {
      this.snackBar.open('Debes habilitar la cámara para continuar', 'Cerrar', { duration: 5000 });
    }
  }

  get canStartExam(): boolean {
    const cameraOk = !this.requireCamera || this.cameraReady;
    return (
      cameraOk &&
      this.inviteeFullName.trim().length >= 2 &&
      !this.isAttemptCooldownActive
    );
  }

  startExam(): void {
    if (this.examBlocked) {
      this.snackBar.open(this.blockMessage, 'Cerrar', { duration: 5000 });
      return;
    }
    if (!this.inviteeFullName.trim()) {
      this.snackBar.open('Ingresa tu nombre completo', 'Cerrar', { duration: 3000 });
      return;
    }
    if (this.requireCamera && !this.cameraReady) {
      this.snackBar.open('La cámara es obligatoria', 'Cerrar', { duration: 3000 });
      return;
    }

    this.api
      .startExamSession(this.token, this.requireCamera ? true : false, this.inviteeFullName)
      .subscribe({
      next: (session) => {
        this.pendingResume = false;
        this.applySession(session);
      },
      error: (err) => {
        const detail = err.error?.detail || 'Error';
        if (detail.includes('ya presentó') || detail.includes('en progreso')) {
          this.examBlocked = true;
          this.blockMessage = detail;
        }
        this.snackBar.open(detail, 'Cerrar', { duration: 5000 });
      },
    });
  }

  private applySession(session: ExamSession): void {
    this.clearPreparingState();
    this.session = session;
    this.requireCamera = session.exam.require_camera !== false;
    this.requireAttemptVideo = Boolean(session.exam.require_attempt_video);
    this.remainingSeconds = session.remaining_seconds;
    this.examStarted = true;
    this.currentAttemptNumber = session.attempt.attempt_number ?? this.currentAttemptNumber;
    this.restoreSavedAnswers(session.saved_answers ?? []);
    this.lockedQuestionIds = new Set(session.locked_question_ids ?? []);
    this.currentIndex = Math.min(
      session.current_question_index ?? 0,
      Math.max(session.questions.length - 1, 0)
    );

    if (session.resumed) {
      this.snackBar.open('Examen reanudado donde lo dejaste', 'OK', { duration: 4000 });
    }

    this.startTimer();
    if (this.enforceQuestionTime) {
      const remainingForQuestion =
        session.question_remaining_seconds ?? this.currentQuestion?.time_seconds ?? 0;
      this.questionRemainingSeconds = remainingForQuestion;
      if (
        this.questionRemainingSeconds <= 0 &&
        this.currentQuestion &&
        !this.isQuestionLocked(this.currentQuestion.id)
      ) {
        void this.advanceFromCurrentQuestion(true);
        return;
      }
      this.startQuestionTimer();
    }

    this.examLockdown.enable();
    this.examIntegrity.start(session.attempt.id, {
      cameraProctoringActive: this.requireCamera,
      onFraudDetected: (message) =>
        this.snackBar.open(message, 'OK', { duration: 3000 }),
    });
    if (this.requireCamera) {
      this.startProctoring();
      this.scheduleAttachStream('exam');
      this.setupQuestionSnapshots(session.questions.length);
      if (session.exam.require_attempt_video) {
        this.startVideoRecording();
      }
      if (!session.resumed) {
        setTimeout(() => this.captureSnapshot('start'), 500);
      }
    }
    this.onQuestionDisplayed(this.currentIndex);
    this.saveProgress();
  }

  private restoreSavedAnswers(savedAnswers: SavedAnswer[]): void {
    this.answers = {};
    this.openAnswers = {};
    for (const saved of savedAnswers) {
      if (saved.open_text) {
        this.openAnswers[saved.question_id] = saved.open_text;
      }
      if (saved.selected_option_ids?.length) {
        this.answers[saved.question_id] = [...saved.selected_option_ids];
      }
    }
  }

  private saveProgress(): void {
    if (!this.session || !this.examStarted || this.examFinished) return;
    this.api
      .saveAttemptProgress(this.session.attempt.id, this.currentIndex, [...this.lockedQuestionIds])
      .subscribe();
  }

  private scheduleAttachStream(target: 'setup' | 'exam'): void {
    afterNextRender(
      () => {
        const videoRef = target === 'exam' ? this.examVideo : this.setupVideo;
        this.attachStreamToVideo(videoRef);
      },
      { injector: this.injector }
    );
  }

  private attachStreamToVideo(videoRef?: ElementRef<HTMLVideoElement>): void {
    const video = videoRef?.nativeElement ?? this.activeVideoElement;
    if (!video || !this.mediaStream) return;

    video.srcObject = this.mediaStream;
    void video.play().catch(() => {
      // Algunos navegadores requieren una interacción previa antes de reproducir.
    });
  }

  private get activeVideoElement(): HTMLVideoElement | undefined {
    if (this.examStarted) {
      return this.examVideo?.nativeElement;
    }
    return this.setupVideo?.nativeElement;
  }

  get requiresAttemptVideo(): boolean {
    const videoRequired =
      this.session?.exam.require_attempt_video ?? this.requireAttemptVideo;
    return this.requireCamera && Boolean(videoRequired);
  }

  get enforceQuestionTime(): boolean {
    return this.session?.exam.enforce_question_time ?? false;
  }

  get currentQuestion(): Question | null {
    return this.session?.questions[this.currentIndex] ?? null;
  }

  get progress(): number {
    if (!this.session) return 0;
    return ((this.currentIndex + 1) / this.session.questions.length) * 100;
  }

  formatTime(seconds: number): string {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
  }

  isQuestionLocked(questionId: string): boolean {
    return this.lockedQuestionIds.has(questionId);
  }

  isQuestionInputDisabled(question: Question): boolean {
    return this.enforceQuestionTime && this.isQuestionLocked(question.id);
  }

  goToQuestion(index: number): void {
    if (this.enforceQuestionTime) return;
    if (index >= 0 && index < (this.session?.questions.length ?? 0)) {
      this.saveCurrentAnswer();
      this.currentIndex = index;
      this.onQuestionDisplayed(index);
      this.saveProgress();
    }
  }

  get canAdvanceTimedQuestion(): boolean {
    const q = this.currentQuestion;
    return (
      this.enforceQuestionTime &&
      !!q &&
      this.isAnswered(q.id) &&
      !this.isQuestionLocked(q.id)
    );
  }

  nextQuestion(): void {
    if (this.enforceQuestionTime) {
      void this.advanceFromCurrentQuestion(false);
      return;
    }
    this.saveCurrentAnswer();
    if (this.session && this.currentIndex < this.session.questions.length - 1) {
      this.currentIndex++;
      this.onQuestionDisplayed(this.currentIndex);
      this.saveProgress();
    }
  }

  prevQuestion(): void {
    if (this.enforceQuestionTime) return;
    this.saveCurrentAnswer();
    if (this.currentIndex > 0) {
      this.currentIndex--;
      this.saveProgress();
    }
  }

  isSelected(questionId: string, optionId: string): boolean {
    return this.answers[questionId]?.includes(optionId) ?? false;
  }

  isAnswered(questionId: string): boolean {
    if ((this.answers[questionId]?.length ?? 0) > 0) {
      return true;
    }
    return Boolean(this.openAnswers[questionId]?.trim());
  }

  toggleOption(question: Question, optionId: string): void {
    if (this.isQuestionInputDisabled(question)) return;
    if (question.question_type === 'multiple_choice') {
      const current = this.answers[question.id] || [];
      if (current.includes(optionId)) {
        this.answers[question.id] = current.filter((id) => id !== optionId);
      } else {
        this.answers[question.id] = [...current, optionId];
      }
    } else {
      this.answers[question.id] = [optionId];
    }
  }

  saveCurrentAnswer(): void {
    const q = this.currentQuestion;
    if (!q || !this.session) return;

    const optionIds = this.answers[q.id] || [];
    const openText = this.openAnswers[q.id];

    this.api
      .submitAnswer(this.session.attempt.id, q.id, optionIds, openText)
      .subscribe();
  }

  private async saveCurrentAnswerAsync(): Promise<void> {
    const q = this.currentQuestion;
    if (!q || !this.session) return;

    const optionIds = this.answers[q.id] || [];
    const openText = this.openAnswers[q.id];

    await firstValueFrom(
      this.api.submitAnswer(this.session.attempt.id, q.id, optionIds, openText)
    );
  }

  submitExam(): void {
    void this.finishExamSubmission();
  }

  private async finishExamSubmission(): Promise<void> {
    if (!this.session || this.isSubmitting) return;

    this.isSubmitting = true;

    try {
      try {
        await this.saveCurrentAnswerAsync();
      } catch {
        // Si falla guardar la última respuesta, igual se intenta finalizar con lo ya persistido.
      }

      let skipVideoRequired = false;
      if (this.requiresAttemptVideo) {
        const uploaded = await this.tryUploadAttemptVideo();
        if (!uploaded) {
          skipVideoRequired = true;
        }
      }

      const result = await firstValueFrom(
        this.api.submitExam(this.session.attempt.id, skipVideoRequired)
      );
      await this.completeExamSubmission((result as { score: number | null }).score);
    } catch (err: unknown) {
      const recovered = await this.tryRecoverSubmittedState();
      if (recovered) {
        return;
      }
      this.snackBar.open(this.extractErrorMessage(err), 'Cerrar', { duration: 5000 });
    } finally {
      this.isSubmitting = false;
    }
  }

  private async completeExamSubmission(score: number | null): Promise<void> {
    if (this.preparingNewAttempt) {
      return;
    }

    this.examFinished = true;
    this.finalScore = score;
    this.examLockdown.disable();
    this.examIntegrity.stop();
    this.resetSnapshotPlan();
    this.stopVideoRecording(true);
    this.stopTimer();
    this.stopQuestionTimer();
    this.stopProctoring();
    this.stopCamera();

    try {
      await this.refreshAttemptOptions();
    } catch {
      // El examen ya fue enviado; la pantalla de resultado no debe bloquearse.
    }
  }

  private async refreshAttemptOptions(): Promise<void> {
    const generation = ++this.refreshAttemptOptionsGeneration;
    const info = await firstValueFrom(this.api.getExamSessionInfo(this.token));
    if (generation !== this.refreshAttemptOptionsGeneration || this.preparingNewAttempt) {
      return;
    }
    this.attemptsRemaining = Number(info['attempts_remaining'] ?? 0);
    this.canStartNewAttempt = Boolean(info['can_start_new_attempt']);
    this.canFinishEarly = Boolean(info['can_finish_early']);
    this.requiresNextAttempt = Boolean(info['requires_next_attempt']);
    if (info['current_attempt_number']) {
      this.currentAttemptNumber = Number(info['current_attempt_number']);
    }
    if (info['exam_finalized']) {
      this.examFinalized = true;
      this.canStartNewAttempt = false;
      this.canFinishEarly = false;
      if (info['final_score'] != null) {
        this.finalScore = Number(info['final_score']);
      }
      this.stopDecisionTimer();
      this.decisionSecondsRemaining = null;
      return;
    }
    if (this.preparingNewAttempt || !this.examFinished) {
      return;
    }
    this.syncAttemptCooldown(info);
    this.syncDecisionTimer(info);
  }

  private applyPendingDecisionState(info: Record<string, unknown>): boolean {
    if (this.preparingNewAttempt) {
      return false;
    }

    if (!Boolean(info['pending_decision'])) {
      return false;
    }

    this.examFinished = true;
    this.examBlocked = false;
    if (info['final_score'] != null) {
      this.finalScore = Number(info['final_score']);
    }
    if (info['auto_finalized']) {
      this.examFinalized = true;
      this.canStartNewAttempt = false;
      this.canFinishEarly = false;
      this.stopDecisionTimer();
      this.decisionSecondsRemaining = null;
      this.snackBar.open('El examen se cerró automáticamente por inactividad', 'OK', {
        duration: 5000,
      });
      return true;
    }

    this.syncAttemptCooldown(info);
    this.syncDecisionTimer(info);
    return true;
  }

  private syncAttemptCooldown(info: Record<string, unknown>): void {
    this.attemptCooldownEnabled = Boolean(info['attempt_cooldown_enabled']);
    this.attemptCooldownSeconds = Number(info['attempt_cooldown_seconds'] ?? 0);
    const remaining = info['attempt_cooldown_remaining_seconds'];
    if (typeof remaining === 'number' && remaining > 0) {
      this.attemptCooldownRemaining = remaining;
      this.startCooldownTimer();
      return;
    }

    this.attemptCooldownRemaining = null;
    this.stopCooldownTimer();
  }

  private syncDecisionTimer(info: Record<string, unknown>): void {
    if (this.preparingNewAttempt || !this.examFinished) {
      this.stopDecisionTimer();
      this.decisionSecondsRemaining = null;
      return;
    }

    const pending = Boolean(info['pending_decision']);
    const remaining = info['decision_seconds_remaining'];
    if (pending && typeof remaining === 'number') {
      this.decisionSecondsRemaining = remaining;
      if (remaining <= 0) {
        this.finishExamEarly(true);
        return;
      }
      this.startDecisionTimer();
      return;
    }

    this.stopDecisionTimer();
    this.decisionSecondsRemaining = null;
  }

  private startDecisionTimer(): void {
    this.stopDecisionTimer();
    if (
      this.preparingNewAttempt ||
      !this.examFinished ||
      this.decisionSecondsRemaining == null ||
      this.decisionSecondsRemaining <= 0
    ) {
      return;
    }

    this.decisionTimerInterval = setInterval(() => {
      if (this.preparingNewAttempt || !this.examFinished) {
        this.stopDecisionTimer();
        return;
      }
      if (this.decisionSecondsRemaining == null) {
        return;
      }
      if (this.decisionSecondsRemaining <= 1) {
        this.decisionSecondsRemaining = 0;
        this.stopDecisionTimer();
        this.finishExamEarly(true);
        return;
      }
      this.decisionSecondsRemaining--;
    }, 1000);
  }

  private stopDecisionTimer(): void {
    if (this.decisionTimerInterval) {
      clearInterval(this.decisionTimerInterval);
      this.decisionTimerInterval = undefined;
    }
  }

  private startCooldownTimer(): void {
    this.stopCooldownTimer();
    if (this.attemptCooldownRemaining == null || this.attemptCooldownRemaining <= 0) {
      return;
    }

    this.cooldownTimerInterval = setInterval(() => {
      if (this.attemptCooldownRemaining == null) {
        return;
      }
      if (this.attemptCooldownRemaining <= 1) {
        this.attemptCooldownRemaining = 0;
        this.stopCooldownTimer();
        void this.onAttemptCooldownFinished();
        return;
      }
      this.attemptCooldownRemaining--;
    }, 1000);
  }

  private stopCooldownTimer(): void {
    if (this.cooldownTimerInterval) {
      clearInterval(this.cooldownTimerInterval);
      this.cooldownTimerInterval = undefined;
    }
  }

  private async onAttemptCooldownFinished(): Promise<void> {
    try {
      if (this.examFinished && !this.examFinalized && !this.preparingNewAttempt) {
        await this.refreshAttemptOptions();
        return;
      }

      if (this.preparingNewAttempt) {
        const info = await firstValueFrom(this.api.getExamSessionInfo(this.token));
        this.canStartNewAttempt = Boolean(info['can_start_new_attempt']);
        this.syncAttemptCooldown(info);
      }
    } catch {
      if (this.attemptsRemaining > 0 && !this.examFinalized) {
        this.canStartNewAttempt = true;
      }
    }
  }

  private async tryRecoverSubmittedState(): Promise<boolean> {
    if (this.preparingNewAttempt) {
      return false;
    }

    try {
      const info = await firstValueFrom(this.api.getExamSessionInfo(this.token));
      const status = String(info['attempt_status'] ?? '');
      if (status !== 'submitted' && status !== 'timed_out') {
        return false;
      }

      const score = info['final_score'] != null ? Number(info['final_score']) : this.finalScore;
      await this.completeExamSubmission(score);
      return true;
    } catch {
      return false;
    }
  }

  private extractErrorMessage(err: unknown): string {
    if (err instanceof HttpErrorResponse) {
      if (err.status === 413) {
        return 'El video del intento supera el tamaño máximo permitido. Finalice el examen en menos tiempo o contacte al administrador.';
      }
      const detail = err.error?.detail;
      if (typeof detail === 'string') {
        return detail;
      }
      if (Array.isArray(detail)) {
        return detail
          .map((item) => {
            if (typeof item === 'object' && item !== null && 'msg' in item) {
              return String((item as { msg: string }).msg);
            }
            return String(item);
          })
          .join('. ');
      }
    }
    if (err instanceof Error && err.message) {
      return err.message;
    }
    return 'No se pudo finalizar el examen';
  }

  private startQuestionTimer(): void {
    this.stopQuestionTimer();
    const q = this.currentQuestion;
    if (!q || this.isQuestionLocked(q.id)) return;

    if (this.questionRemainingSeconds <= 0) {
      this.questionRemainingSeconds = q.time_seconds;
    }
    this.questionTimerInterval = setInterval(() => {
      this.questionRemainingSeconds--;
      if (this.questionRemainingSeconds <= 0) {
        this.onQuestionTimeExpired();
      }
    }, 1000);
  }

  private stopQuestionTimer(): void {
    if (this.questionTimerInterval) {
      clearInterval(this.questionTimerInterval);
      this.questionTimerInterval = undefined;
    }
  }

  private async advanceFromCurrentQuestion(timedOut: boolean): Promise<void> {
    if (!this.session || this.examFinished) return;

    const q = this.currentQuestion;
    if (!q || this.isQuestionLocked(q.id)) return;

    if (this.enforceQuestionTime && !timedOut && !this.isAnswered(q.id)) return;

    this.stopQuestionTimer();

    // Solo persistir si hay respuesta; timeout sin respuesta = 0 puntos, no incorrecta.
    if (this.isAnswered(q.id)) {
      try {
        await this.saveCurrentAnswerAsync();
      } catch {
        // Continuar el avance aunque falle el guardado puntual.
      }
    }

    this.lockedQuestionIds.add(q.id);

    if (timedOut) {
      this.snackBar.open('Tiempo agotado para esta pregunta', 'OK', { duration: 3000 });
    }

    const isLast = this.currentIndex >= this.session.questions.length - 1;
    if (isLast) {
      this.submitExam();
      return;
    }

    this.currentIndex++;
    this.onQuestionDisplayed(this.currentIndex);
    this.saveProgress();
    this.questionRemainingSeconds = 0;
    this.startQuestionTimer();
  }

  private onQuestionTimeExpired(): void {
    void this.advanceFromCurrentQuestion(true);
  }

  private startTimer(): void {
    this.stopTimer();
    // Se calcula contra una hora límite: las pestañas en segundo plano ralentizan setInterval.
    const deadline = Date.now() + Math.max(0, this.remainingSeconds) * 1000;
    const tick = () => {
      this.remainingSeconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      if (this.remainingSeconds <= 0) {
        this.stopTimer();
        this.submitExam();
        this.snackBar.open(
          'Tiempo agotado. El examen se finalizó automáticamente; las preguntas sin responder cuentan con 0 puntos.',
          'OK',
          { duration: 6000 },
        );
      }
    };
    this.timerInterval = setInterval(tick, 1000);
    tick();
  }

  private stopTimer(): void {
    if (this.timerInterval) {
      clearInterval(this.timerInterval);
    }
  }

  private startProctoring(): void {
    if (!this.requireCamera) return;
    this.proctoringInterval = setInterval(() => this.captureAndAnalyze(), 5000);
  }

  private stopProctoring(): void {
    if (this.proctoringInterval) {
      clearInterval(this.proctoringInterval);
    }
  }

  private startVideoRecording(): void {
    if (!this.mediaStream || typeof MediaRecorder === 'undefined') {
      this.snackBar.open('Tu navegador no soporta grabación de video', 'Cerrar', { duration: 5000 });
      return;
    }

    this.recordedVideoChunks = [];
    try {
      const mimeType = this.getSupportedVideoMimeType();
      const options: MediaRecorderOptions = {
        videoBitsPerSecond: 350_000,
      };
      if (MediaRecorder.isTypeSupported(mimeType)) {
        options.mimeType = mimeType;
      }
      this.mediaRecorder = new MediaRecorder(this.mediaStream, options);
    } catch {
      this.mediaRecorder = new MediaRecorder(this.mediaStream, { videoBitsPerSecond: 350_000 });
    }

    this.mediaRecorder.ondataavailable = (event) => {
      if (event.data.size > 0) {
        this.recordedVideoChunks.push(event.data);
      }
    };
    this.mediaRecorder.onerror = () => {
      this.isRecordingVideo = false;
      this.snackBar.open('Error al grabar el video del intento', 'Cerrar', { duration: 4000 });
    };
    this.mediaRecorder.start(1000);
    this.isRecordingVideo = true;
  }

  private getSupportedVideoMimeType(): string {
    const candidates = ['video/webm;codecs=vp8', 'video/webm', 'video/mp4'];
    return candidates.find((type) => MediaRecorder.isTypeSupported(type)) ?? 'video/webm';
  }

  private async tryUploadAttemptVideo(): Promise<boolean> {
    let blob: Blob;
    try {
      blob = await this.prepareAttemptVideoBlob();
    } catch (err: unknown) {
      this.snackBar.open(this.extractErrorMessage(err), 'Cerrar', { duration: 5000 });
      return false;
    }

    for (let attempt = 1; attempt <= this.maxVideoUploadAttempts; attempt++) {
      try {
        await firstValueFrom(this.api.uploadAttemptVideo(this.session!.attempt.id, blob));
        if (attempt > 1) {
          this.snackBar.open('Video del intento enviado correctamente', 'OK', { duration: 3000 });
        }
        return true;
      } catch {
        const isLastAttempt = attempt === this.maxVideoUploadAttempts;
        const message = isLastAttempt
          ? 'No se pudo enviar el video tras 3 intentos. El examen se enviará sin video.'
          : `Error al enviar el video (intento ${attempt} de ${this.maxVideoUploadAttempts}). Reintentando...`;
        this.snackBar.open(message, isLastAttempt ? 'OK' : 'Cerrar', {
          duration: isLastAttempt ? 6000 : 4000,
        });
        if (isLastAttempt) {
          return false;
        }
        await this.delay(attempt * 1000);
      }
    }

    return false;
  }

  private delay(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  private async prepareAttemptVideoBlob(): Promise<Blob> {
    if (!this.mediaRecorder || this.mediaRecorder.state === 'inactive') {
      throw new Error('No hay grabación de video disponible');
    }

    const recorder = this.mediaRecorder;
    await new Promise<void>((resolve, reject) => {
      const onStop = (): void => {
        recorder.removeEventListener('stop', onStop);
        resolve();
      };
      recorder.addEventListener('stop', onStop);
      recorder.addEventListener(
        'error',
        () => reject(new Error('Error al detener la grabación de video')),
        { once: true }
      );

      try {
        if (recorder.state === 'recording') {
          recorder.requestData();
        }
        recorder.stop();
      } catch {
        reject(new Error('Error al detener la grabación de video'));
      }
    });

    this.isRecordingVideo = false;
    this.mediaRecorder = undefined;

    const mimeType = recorder.mimeType || 'video/webm';
    const blob = new Blob(this.recordedVideoChunks, { type: mimeType });
    if (!blob.size) {
      throw new Error('La grabación de video está vacía');
    }

    return blob;
  }

  private stopVideoRecording(clearChunks: boolean): void {
    if (this.mediaRecorder && this.mediaRecorder.state !== 'inactive') {
      try {
        if (this.mediaRecorder.state === 'recording') {
          this.mediaRecorder.requestData();
        }
        this.mediaRecorder.stop();
      } catch {
        // Ignorar errores al detener un grabador ya finalizado.
      }
    }
    this.mediaRecorder = undefined;
    this.isRecordingVideo = false;
    if (clearChunks) {
      this.recordedVideoChunks = [];
    }
  }

  private setupQuestionSnapshots(questionCount: number): void {
    this.resetSnapshotPlan();
    if (questionCount <= 0) return;

    const targetCount = Math.min(this.progressSnapshotCount, questionCount);
    const indices = Array.from({ length: questionCount }, (_, index) => index);
    for (let index = indices.length - 1; index > 0; index -= 1) {
      const swapIndex = Math.floor(Math.random() * (index + 1));
      [indices[index], indices[swapIndex]] = [indices[swapIndex], indices[index]];
    }
    indices.slice(0, targetCount).forEach((index) => this.snapshotQuestionIndices.add(index));
  }

  private resetSnapshotPlan(): void {
    this.snapshotQuestionIndices.clear();
    this.capturedSnapshotQuestions.clear();
  }

  private onQuestionDisplayed(questionIndex: number): void {
    if (!this.requireCamera || !this.examStarted || this.examFinished) return;
    if (!this.snapshotQuestionIndices.has(questionIndex)) return;
    if (this.capturedSnapshotQuestions.has(questionIndex)) return;

    this.capturedSnapshotQuestions.add(questionIndex);
    setTimeout(() => this.captureSnapshot('progress'), 300);
  }

  private captureSnapshot(snapshotType: 'start' | 'progress'): void {
    if (!this.requireCamera) return;
    const video = this.activeVideoElement;
    if (!this.session || !video || !this.canvasElement?.nativeElement) return;

    const canvas = this.canvasElement.nativeElement;
    canvas.width = video.videoWidth || 320;
    canvas.height = video.videoHeight || 240;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.drawImage(video, 0, 0);
    canvas.toBlob(
      (blob) => {
        if (blob && this.session) {
          this.api.uploadAttemptSnapshot(this.session.attempt.id, snapshotType, blob).subscribe();
        }
      },
      'image/jpeg',
      0.8
    );
  }

  private captureAndAnalyze(): void {
    const video = this.activeVideoElement;
    if (!this.session || !video || !this.canvasElement?.nativeElement) return;
    const canvas = this.canvasElement.nativeElement;
    canvas.width = video.videoWidth || 320;
    canvas.height = video.videoHeight || 240;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.drawImage(video, 0, 0);
    canvas.toBlob((blob) => {
      if (blob && this.session) {
        const mouseEvents = this.examIntegrity.consumeMouseEvents();
        this.api.sendProctoringData(this.session.attempt.id, blob, mouseEvents).subscribe({
          next: (result) => {
            if (result.fraud_detected) {
              this.snackBar.open('Comportamiento sospechoso detectado', 'OK', { duration: 3000 });
            }
          },
        });
      }
    }, 'image/jpeg', 0.7);
  }

  private stopCamera(): void {
    this.stopVideoRecording(false);
    this.mediaStream?.getTracks().forEach((t) => t.stop());
    this.mediaStream = undefined;
  }
}
