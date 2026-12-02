import { Component, inject, OnInit } from '@angular/core';
import { DecimalPipe } from '@angular/common';
import { FormArray, FormBuilder, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { MatCardModule } from '@angular/material/card';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatSelectModule } from '@angular/material/select';
import { MatButtonModule } from '@angular/material/button';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MatDialog, MatDialogModule } from '@angular/material/dialog';
import { MatSliderModule } from '@angular/material/slider';
import { ApiService } from '../../core/services/api.service';
import { Exam, ExamBankConfig, QuestionBank } from '../../core/models';
import { DeleteExamDialogComponent } from './delete-exam-dialog.component';

@Component({
  selector: 'app-exams',
  standalone: true,
  imports: [
    DecimalPipe,
    RouterLink,
    ReactiveFormsModule,
    MatCardModule,
    MatFormFieldModule,
    MatInputModule,
    MatSelectModule,
    MatButtonModule,
    MatCheckboxModule,
    MatSnackBarModule,
    MatIconModule,
    MatTooltipModule,
    MatDialogModule,
    MatSliderModule,
  ],
  templateUrl: './exams.component.html',
  styleUrl: './exams.component.scss',
})
export class ExamsComponent implements OnInit {
  private readonly api = inject(ApiService);
  private readonly fb = inject(FormBuilder);
  private readonly snackBar = inject(MatSnackBar);
  private readonly dialog = inject(MatDialog);
  private readonly route = inject(ActivatedRoute);
  /** Examen a abrir en edición al cargar (?edit=<id>, p. ej. desde el dashboard). */
  private pendingEditExamId: string | null = null;

  exams: Exam[] = [];
  banks: QuestionBank[] = [];
  showForm = false;
  editingExamId: string | null = null;
  cloningExamId: string | null = null;

  form = this.fb.group({
    title: ['', Validators.required],
    description: [''],
    bank_configs: this.fb.array<FormGroup>([]),
    mode: ['simulation', Validators.required],
    total_score: [100, [Validators.required, Validators.min(1)]],
    // Nota mínima para aprobar, en puntos. Se valida contra total_score en saveExam.
    passing_score: [60 as number | null, [Validators.required, Validators.min(0.01)]],
    starts_at: [this.defaultStartsAtLocal(), Validators.required],
    closes_at: [this.defaultClosesAtLocal(), Validators.required],
    random_selection: [true],
    enforce_question_time: [false],
    // Duración total en minutos; solo aplica sin control de tiempo por pregunta.
    duration_minutes: [null as number | null, [Validators.min(1), Validators.max(1440)]],
    require_camera: [true],
    require_attempt_video: [false],
    max_attempts: [1, [Validators.required, Validators.min(1)]],
    attempt_policy: ['flexible', Validators.required],
    proctoring_sensitivity: [4, [Validators.required, Validators.min(1), Validators.max(10)]],
    attempt_cooldown_enabled: [false],
    // min(1) se valida en saveExam solo si el cooldown está activo;
    // con cooldown desactivado el backend guarda 0 y min(1) bloqueaba el form en silencio.
    attempt_cooldown_seconds: [60],
  });

  /**
   * Al crear, mientras el docente no cambie la nota de aprobación, sigue al 60 % del total.
   * Al editar nunca se recalcula: disable() también emite valueChanges y pisaría la nota guardada.
   */
  private readonly syncDefaultPassingScore = this.form
    .get('total_score')!
    .valueChanges.pipe(takeUntilDestroyed())
    .subscribe((total) => {
      const passing = this.form.get('passing_score')!;
      if (!this.isEditing && !passing.dirty && Number(total) > 0) {
        passing.setValue(this.defaultPassingScore(Number(total)), { emitEvent: false });
      }
    });

  defaultPassingScore(total: number): number {
    return Math.round(total * 0.6 * 100) / 100;
  }

  /** Porcentaje que representa la nota de aprobación sobre el puntaje total. */
  get passingPercentageHint(): string | null {
    const total = Number(this.form.get('total_score')?.value);
    const passing = Number(this.form.get('passing_score')?.value);
    if (!(total > 0) || !(passing > 0)) return null;
    const pct = (passing / total) * 100;
    return `${pct.toLocaleString('es-CO', { maximumFractionDigits: 1 })} % del puntaje total`;
  }

  get bankConfigs(): FormArray<FormGroup> {
    return this.form.get('bank_configs') as FormArray<FormGroup>;
  }

  private createBankConfigGroup(config?: Partial<ExamBankConfig>): FormGroup {
    return this.fb.group({
      question_bank_id: [config?.question_bank_id ?? '', Validators.required],
      question_count: [config?.question_count ?? 1, [Validators.required, Validators.min(1)]],
    });
  }

  private resetBankConfigs(configs: Partial<ExamBankConfig>[]): void {
    this.bankConfigs.clear();
    for (const config of configs) {
      this.bankConfigs.push(this.createBankConfigGroup(config));
    }
  }

  addBankConfig(): void {
    this.bankConfigs.push(this.createBankConfigGroup());
  }

  removeBankConfig(index: number): void {
    if (this.bankConfigs.length > 1) {
      this.bankConfigs.removeAt(index);
    }
  }

  /** Bancos que aún pueden elegirse en la fila indicada (sin repetir los de otras filas). */
  availableBanksFor(index: number): QuestionBank[] {
    const usedIds = new Set(
      this.bankConfigs.controls
        .filter((_, i) => i !== index)
        .map((group) => String(group.get('question_bank_id')?.value ?? ''))
        .filter(Boolean),
    );
    return this.banks.filter((bank) => !usedIds.has(bank.id));
  }

  bankAvailableQuestions(bankId: string | null | undefined): number | null {
    const bank = this.banks.find((b) => b.id === bankId);
    return bank?.question_count ?? null;
  }

  bankName(bankId: string): string {
    return this.banks.find((b) => b.id === bankId)?.name ?? 'Banco';
  }

  get totalQuestionCount(): number {
    return this.bankConfigs.controls.reduce(
      (sum, group) => sum + (Number(group.get('question_count')?.value) || 0),
      0,
    );
  }

  get canAddBank(): boolean {
    return this.bankConfigs.length < this.banks.length;
  }

  examBankSummary(exam: Exam): string {
    const configs = exam.bank_configs?.length
      ? exam.bank_configs
      : [{ question_bank_id: exam.question_bank_id, question_count: exam.question_count }];
    return configs.map((c) => `${this.bankName(c.question_bank_id)} (${c.question_count})`).join(', ');
  }

  defaultStartsAtLocal(): string {
    return this.toDatetimeLocal(new Date().toISOString());
  }

  defaultClosesAtLocal(): string {
    const d = new Date();
    d.setDate(d.getDate() + 7);
    return this.toDatetimeLocal(d.toISOString());
  }

  toDatetimeLocal(iso: string): string {
    const d = new Date(iso);
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }

  formatExamDate(iso: string): string {
    return new Date(iso).toLocaleString();
  }

  sensitivityLabel(value: number | null | undefined): string {
    const level = Number(value ?? 4);
    if (level <= 2) return 'Muy baja';
    if (level <= 4) return 'Baja';
    if (level <= 6) return 'Media';
    if (level <= 8) return 'Alta';
    return 'Muy alta';
  }

  get showAttemptCooldownFields(): boolean {
    return Number(this.form.get('max_attempts')?.value ?? 1) > 1;
  }

  get showDurationField(): boolean {
    return !this.form.get('enforce_question_time')?.value;
  }

  private resolveDurationMinutes(enforceQuestionTime: unknown, value: unknown): number | null {
    if (Boolean(enforceQuestionTime) || value === null || value === undefined || value === '') {
      return null;
    }
    const minutes = Number(value);
    return Number.isFinite(minutes) && minutes > 0 ? Math.round(minutes) : null;
  }

  get showCameraDependentFields(): boolean {
    return Boolean(this.form.get('require_camera')?.value);
  }

  formatCooldownDuration(totalSeconds: number): string {
    if (totalSeconds >= 3600) {
      const hours = Math.floor(totalSeconds / 3600);
      const minutes = Math.floor((totalSeconds % 3600) / 60);
      return minutes > 0 ? `${hours} h ${minutes} min` : `${hours} h`;
    }
    if (totalSeconds >= 60) {
      const minutes = Math.floor(totalSeconds / 60);
      const seconds = totalSeconds % 60;
      return seconds > 0 ? `${minutes} min ${seconds} s` : `${minutes} min`;
    }
    return `${totalSeconds} s`;
  }

  ngOnInit(): void {
    this.pendingEditExamId = this.route.snapshot.queryParamMap.get('edit');
    this.loadData();
  }

  get isEditing(): boolean {
    return this.editingExamId !== null;
  }

  get editingExam(): Exam | undefined {
    return this.exams.find((e) => e.id === this.editingExamId);
  }

  get isRestrictedEdit(): boolean {
    return this.isEditing && !!this.editingExam?.has_attempts;
  }

  loadData(): void {
    this.api.getExams().subscribe((e) => {
      this.exams = e;
      if (this.pendingEditExamId) {
        const exam = e.find((item) => item.id === this.pendingEditExamId);
        this.pendingEditExamId = null;
        if (exam) this.openEditForm(exam);
      }
    });
    this.api.getQuestionBanks().subscribe((b) => (this.banks = b));
  }

  openCreateForm(): void {
    this.editingExamId = null;
    this.form.reset({
      title: '',
      description: '',
      mode: 'simulation',
      total_score: 100,
      passing_score: 60,
      starts_at: this.defaultStartsAtLocal(),
      closes_at: this.defaultClosesAtLocal(),
      random_selection: true,
      enforce_question_time: false,
      duration_minutes: null,
      require_camera: true,
      require_attempt_video: false,
      max_attempts: 1,
      attempt_policy: 'flexible',
      proctoring_sensitivity: 4,
      attempt_cooldown_enabled: false,
      attempt_cooldown_seconds: 60,
    });
    // Se arma después de form.reset(): reset() deja en null los controles del FormArray.
    // Con un único banco disponible se preselecciona para no obligar a elegirlo.
    const onlyBank = this.banks.length === 1 ? this.banks[0] : null;
    this.resetBankConfigs([
      {
        question_bank_id: onlyBank?.id ?? '',
        question_count: Math.max(1, Math.min(10, onlyBank?.question_count ?? 10)),
      },
    ]);
    this.form.enable();
    // Pristine: la nota de aprobación sigue al 60 % del total hasta que el docente la cambie.
    this.form.get('passing_score')?.markAsPristine();
    this.showForm = true;
  }

  openEditForm(exam: Exam): void {
    this.editingExamId = exam.id;
    this.resetBankConfigs(
      exam.bank_configs?.length
        ? exam.bank_configs
        : [{ question_bank_id: exam.question_bank_id, question_count: exam.question_count }],
    );
    this.form.patchValue({
      title: exam.title,
      description: exam.description,
      mode: exam.mode,
      total_score: exam.total_score,
      passing_score: exam.passing_score ?? this.defaultPassingScore(exam.total_score),
      starts_at: this.toDatetimeLocal(exam.starts_at || exam.closes_at),
      closes_at: this.toDatetimeLocal(exam.closes_at),
      random_selection: exam.random_selection,
      enforce_question_time: exam.enforce_question_time,
      duration_minutes: exam.enforce_question_time ? null : (exam.duration_minutes ?? null),
      require_camera: exam.require_camera ?? true,
      require_attempt_video: exam.require_attempt_video,
      max_attempts: exam.max_attempts,
      attempt_policy: exam.attempt_policy,
      proctoring_sensitivity: Math.round((exam.proctoring_sensitivity ?? 0.4) * 10),
      attempt_cooldown_enabled: exam.attempt_cooldown_enabled ?? false,
      attempt_cooldown_seconds:
        exam.attempt_cooldown_seconds && exam.attempt_cooldown_seconds > 0
          ? exam.attempt_cooldown_seconds
          : 60,
    });
    if (exam.has_attempts) {
      this.bankConfigs.disable();
      this.form.get('mode')?.disable();
      this.form.get('total_score')?.disable();
      this.form.get('starts_at')?.disable();
      this.form.get('closes_at')?.disable();
      this.form.get('random_selection')?.disable();
      this.form.get('enforce_question_time')?.disable();
      this.form.get('duration_minutes')?.disable();
      this.form.get('require_camera')?.disable();
      this.form.get('require_attempt_video')?.disable();
      this.form.get('max_attempts')?.disable();
      this.form.get('attempt_policy')?.disable();
      this.form.get('proctoring_sensitivity')?.disable();
      this.form.get('attempt_cooldown_enabled')?.disable();
      this.form.get('attempt_cooldown_seconds')?.disable();
      // La nota de aprobación sigue editable: no recalifica intentos, solo define quién aprueba.
    } else {
      this.form.enable();
    }
    // Dirty: al editar se respeta la nota guardada aunque cambie el puntaje total.
    this.form.get('passing_score')?.markAsDirty();
    this.showForm = true;
  }

  cancelForm(): void {
    this.showForm = false;
    this.editingExamId = null;
    this.form.enable();
  }

  saveExam(): void {
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      const message = this.bankConfigs.invalid
        ? 'Selecciona el banco y la cantidad de preguntas (mínimo 1) en cada fila de bancos'
        : 'Revisa los campos del formulario; hay datos inválidos';
      this.snackBar.open(message, 'Cerrar', { duration: 4000 });
      return;
    }

    const raw = this.form.getRawValue();
    const title = String(raw.title ?? '').trim();
    if (!title) {
      this.form.get('title')?.setErrors({ required: true });
      this.form.get('title')?.markAsTouched();
      this.snackBar.open('El título es obligatorio', 'Cerrar', { duration: 4000 });
      return;
    }

    const bankConfigs: ExamBankConfig[] = this.bankConfigs.controls.map((group) => ({
      question_bank_id: String(group.get('question_bank_id')?.value ?? ''),
      question_count: Number(group.get('question_count')?.value),
    }));
    if (!bankConfigs.length) {
      this.snackBar.open('Agrega al menos un banco de preguntas', 'Cerrar', { duration: 4000 });
      return;
    }
    for (const config of bankConfigs) {
      const available = this.bankAvailableQuestions(config.question_bank_id);
      if (available !== null && config.question_count > available) {
        this.snackBar.open(
          `El banco "${this.bankName(config.question_bank_id)}" solo tiene ${available} preguntas`,
          'Cerrar',
          { duration: 4000 },
        );
        return;
      }
    }

    const startsAt = new Date(String(raw.starts_at));
    const closesAt = new Date(String(raw.closes_at));
    if (Number.isNaN(startsAt.getTime()) || Number.isNaN(closesAt.getTime())) {
      this.snackBar.open('Indica fechas de inicio y cierre válidas', 'Cerrar', { duration: 4000 });
      return;
    }
    if (startsAt >= closesAt) {
      this.snackBar.open('La fecha de inicio debe ser anterior a la fecha de cierre', 'Cerrar', {
        duration: 4000,
      });
      return;
    }
    const totalScore = Number(raw.total_score);
    const passingScore = Number(raw.passing_score);
    if (!(passingScore > 0) || passingScore > totalScore) {
      this.form.get('passing_score')?.markAsTouched();
      this.snackBar.open(
        'La nota de aprobación debe ser mayor que 0 y no superar la calificación total',
        'Cerrar',
        { duration: 4000 },
      );
      return;
    }
    if (Boolean(raw.attempt_cooldown_enabled) && Number(raw.max_attempts) < 2) {
      this.snackBar.open('La espera entre intentos requiere al menos 2 intentos', 'Cerrar', {
        duration: 4000,
      });
      return;
    }
    if (Boolean(raw.attempt_cooldown_enabled) && Number(raw.attempt_cooldown_seconds) < 1) {
      this.snackBar.open('Indica los segundos de espera entre intentos', 'Cerrar', {
        duration: 4000,
      });
      return;
    }

    const data = {
      title,
      description: String(raw.description ?? '').trim(),
      question_bank_id: bankConfigs[0].question_bank_id,
      bank_configs: bankConfigs,
      mode: String(raw.mode ?? 'simulation'),
      total_score: totalScore,
      passing_score: passingScore,
      question_count: bankConfigs.reduce((sum, c) => sum + c.question_count, 0),
      starts_at: startsAt.toISOString(),
      closes_at: closesAt.toISOString(),
      random_selection: Boolean(raw.random_selection),
      enforce_question_time: Boolean(raw.enforce_question_time),
      duration_minutes: this.resolveDurationMinutes(raw.enforce_question_time, raw.duration_minutes),
      require_camera: Boolean(raw.require_camera),
      require_attempt_video: Boolean(raw.require_camera) && Boolean(raw.require_attempt_video),
      max_attempts: Number(raw.max_attempts),
      attempt_policy: String(raw.attempt_policy ?? 'flexible'),
      proctoring_sensitivity: Number(raw.proctoring_sensitivity) / 10,
      attempt_cooldown_enabled: Boolean(raw.attempt_cooldown_enabled),
      attempt_cooldown_seconds: Boolean(raw.attempt_cooldown_enabled)
        ? Number(raw.attempt_cooldown_seconds)
        : 0,
      selected_question_ids: [] as string[],
    };

    const request$ = this.isEditing
      ? this.api.updateExam(this.editingExamId!, data)
      : this.api.createExam(data);

    request$.subscribe({
      next: () => {
        const wasEditing = this.isEditing;
        this.cancelForm();
        this.loadData();
        this.snackBar.open(wasEditing ? 'Examen actualizado' : 'Examen creado', 'OK', {
          duration: 2000,
        });
      },
      error: (err) => this.snackBar.open(this.formatApiError(err), 'Cerrar', { duration: 4000 }),
    });
  }

  private formatApiError(err: { error?: { detail?: unknown } }): string {
    const detail = err.error?.detail;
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
    if (typeof detail === 'string') {
      return detail;
    }
    return 'Error';
  }

  /** Clona la configuración (sin invitaciones) y abre la copia para revisarla. */
  cloneExam(exam: Exam): void {
    if (this.cloningExamId) return;
    this.cloningExamId = exam.id;
    this.api.cloneExam(exam.id).subscribe({
      next: (clone) => {
        this.cloningExamId = null;
        this.exams = [clone, ...this.exams.filter((e) => e.id !== clone.id)];
        this.openEditForm(clone);
        this.loadData();
        this.snackBar.open(
          'Examen clonado sin invitaciones. Revisa el título y las fechas de la copia.',
          'OK',
          { duration: 4000 },
        );
      },
      error: (err) => {
        this.cloningExamId = null;
        this.snackBar.open(this.formatApiError(err), 'Cerrar', { duration: 4000 });
      },
    });
  }

  deleteExam(exam: Exam): void {
    const dialogRef = this.dialog.open(DeleteExamDialogComponent, {
      width: '480px',
      maxWidth: '95vw',
      data: {
        title: exam.title,
        hasAttempts: Boolean(exam.has_attempts),
      },
    });

    dialogRef.afterClosed().subscribe((confirmed) => {
      if (!confirmed) return;

      this.api.deleteExam(exam.id).subscribe({
        next: () => {
          this.snackBar.open('Examen eliminado', 'OK', { duration: 2000 });
          this.loadData();
        },
        error: (err) =>
          this.snackBar.open(err.error?.detail || 'Error al eliminar', 'Cerrar', {
            duration: 4000,
          }),
      });
    });
  }
}
