import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideNoopAnimations } from '@angular/platform-browser/animations';
import { provideRouter } from '@angular/router';
import { of } from 'rxjs';
import { ApiService } from '../../core/services/api.service';
import { Exam, QuestionBank } from '../../core/models';
import { ExamsComponent } from './exams.component';

describe('ExamsComponent (multi-banco)', () => {
  let fixture: ComponentFixture<ExamsComponent>;
  let component: ExamsComponent;
  let api: jasmine.SpyObj<ApiService>;

  const banks: QuestionBank[] = [
    { id: 'b1', name: 'Banco 1', description: '', owner_id: 'o', created_at: '', question_count: 10 },
    { id: 'b2', name: 'Banco 2', description: '', owner_id: 'o', created_at: '', question_count: 5 },
  ];

  beforeEach(async () => {
    api = jasmine.createSpyObj<ApiService>('ApiService', [
      'getExams',
      'getQuestionBanks',
      'createExam',
      'updateExam',
      'cloneExam',
    ]);
    api.getExams.and.returnValue(of([]));
    api.getQuestionBanks.and.returnValue(of(banks));
    api.createExam.and.returnValue(of({} as Exam));

    await TestBed.configureTestingModule({
      imports: [ExamsComponent],
      providers: [provideNoopAnimations(), provideRouter([]), { provide: ApiService, useValue: api }],
    }).compileComponents();

    fixture = TestBed.createComponent(ExamsComponent);
    component = fixture.componentInstance;
    fixture.detectChanges();
  });

  function fillCreateForm(): void {
    component.openCreateForm();
    fixture.detectChanges();
    component.form.patchValue({ title: 'Examen' });
    component.bankConfigs.at(0).patchValue({ question_bank_id: 'b1', question_count: 3 });
    fixture.detectChanges();
  }

  it('el formulario de creación es válido tras elegir banco y cantidad', () => {
    fillCreateForm();
    expect(component.form.valid).withContext(JSON.stringify(component.form.getRawValue())).toBeTrue();
  });

  it('permite agregar un segundo banco', () => {
    fillCreateForm();
    expect(component.canAddBank).toBeTrue();
    const button: HTMLButtonElement | undefined = Array.from(
      fixture.nativeElement.querySelectorAll('button') as NodeListOf<HTMLButtonElement>,
    ).find((b) => b.textContent?.includes('Agregar otro banco'));
    expect(button?.disabled).toBeFalse();
  });

  it('guarda el examen enviando bank_configs', () => {
    fillCreateForm();
    component.addBankConfig();
    component.bankConfigs.at(1).patchValue({ question_bank_id: 'b2', question_count: 2 });
    component.saveExam();
    expect(api.createExam).toHaveBeenCalled();
    const payload = api.createExam.calls.mostRecent().args[0] as Record<string, unknown>;
    expect(payload['bank_configs']).toEqual([
      { question_bank_id: 'b1', question_count: 3 },
      { question_bank_id: 'b2', question_count: 2 },
    ]);
    expect(payload['question_count']).toBe(5);
  });

  it('con un único banco: lo preselecciona y permite guardar sin agregar otro', () => {
    component.banks = [banks[0]];
    component.openCreateForm();
    fixture.detectChanges();

    expect(component.canAddBank).toBeFalse();
    expect(component.bankConfigs.at(0).value).toEqual({ question_bank_id: 'b1', question_count: 10 });

    component.form.patchValue({ title: 'Examen' });
    component.bankConfigs.at(0).patchValue({ question_count: 4 });
    component.saveExam();

    expect(api.createExam).toHaveBeenCalled();
    const payload = api.createExam.calls.mostRecent().args[0] as Record<string, unknown>;
    expect(payload['bank_configs']).toEqual([{ question_bank_id: 'b1', question_count: 4 }]);
  });

  it('envía la duración en minutos cuando no se controla el tiempo por pregunta', () => {
    fillCreateForm();
    expect(component.showDurationField).toBeTrue();
    component.form.patchValue({ duration_minutes: 45 });
    component.saveExam();
    const payload = api.createExam.calls.mostRecent().args[0] as Record<string, unknown>;
    expect(payload['duration_minutes']).toBe(45);
  });

  it('oculta y descarta la duración al controlar el tiempo por pregunta', () => {
    fillCreateForm();
    component.form.patchValue({ duration_minutes: 45, enforce_question_time: true });
    fixture.detectChanges();
    expect(component.showDurationField).toBeFalse();
    component.saveExam();
    const payload = api.createExam.calls.mostRecent().args[0] as Record<string, unknown>;
    expect(payload['duration_minutes']).toBeNull();
  });

  it('clona un examen y abre la copia en el formulario de edición', () => {
    const clone = {
      id: 'clone-1',
      title: 'Copia de Parcial',
      description: '',
      mode: 'real',
      status: 'draft',
      total_score: 50,
      question_count: 3,
      starts_at: new Date(Date.now() + 3600_000).toISOString(),
      closes_at: new Date(Date.now() + 7 * 86400_000).toISOString(),
      random_selection: true,
      enforce_question_time: false,
      require_camera: false,
      require_attempt_video: false,
      max_attempts: 1,
      attempt_policy: 'flexible',
      question_bank_id: 'b1',
      bank_configs: [{ question_bank_id: 'b1', question_count: 3 }],
      has_attempts: false,
    } as unknown as Exam;
    api.cloneExam.and.returnValue(of(clone));

    component.cloneExam({ ...clone, id: 'source-1', title: 'Parcial' } as Exam);

    expect(api.cloneExam).toHaveBeenCalledOnceWith('source-1');
    expect(component.showForm).toBeTrue();
    expect(component.editingExamId).toBe('clone-1');
    expect(component.form.get('title')?.value).toBe('Copia de Parcial');
    expect(component.cloningExamId).toBeNull();
  });

  it('la nota de aprobación sigue al 60 % del total hasta que el docente la cambia', () => {
    component.openCreateForm();
    component.form.get('total_score')!.setValue(5);
    expect(component.form.get('passing_score')!.value).toBe(3);

    component.form.get('passing_score')!.setValue(3.5);
    component.form.get('passing_score')!.markAsDirty();
    component.form.get('total_score')!.setValue(10);
    expect(component.form.get('passing_score')!.value).toBe(3.5);
    expect(component.passingPercentageHint).toContain('35');
  });

  it('envía la nota de aprobación al crear el examen', () => {
    fillCreateForm();
    component.form.patchValue({ total_score: 5 });
    component.form.patchValue({ passing_score: 3 });
    component.saveExam();
    const payload = api.createExam.calls.mostRecent().args[0] as Record<string, unknown>;
    expect(payload['passing_score']).toBe(3);
  });

  it('no envía una nota de aprobación mayor que la calificación total', () => {
    fillCreateForm();
    component.form.patchValue({ total_score: 5, passing_score: 6 });
    component.saveExam();
    expect(api.createExam).not.toHaveBeenCalled();
  });

  it('al editar conserva la nota guardada y la deja editable aunque haya intentos', () => {
    const exam = {
      id: 'e1', title: 'Parcial', description: '', mode: 'real', status: 'draft',
      total_score: 5, passing_score: 3.5, passing_percentage: 70, question_count: 3,
      starts_at: new Date().toISOString(), closes_at: new Date(Date.now() + 86400_000).toISOString(),
      random_selection: true, enforce_question_time: false, require_camera: false,
      require_attempt_video: false, max_attempts: 1, attempt_policy: 'flexible',
      proctoring_sensitivity: 0.4, attempt_cooldown_enabled: false, attempt_cooldown_seconds: 0,
      question_bank_id: 'b1', bank_configs: [{ question_bank_id: 'b1', question_count: 3 }],
      has_attempts: true,
    } as Exam;
    component.exams = [exam];
    component.openEditForm(exam);
    expect(component.form.get('passing_score')!.value).toBe(3.5);
    expect(component.form.get('passing_score')!.enabled).toBeTrue();
    expect(component.form.get('total_score')!.disabled).toBeTrue();
  });
});
