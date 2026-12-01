import { Component, inject, OnInit } from '@angular/core';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { MatCardModule } from '@angular/material/card';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatInputModule } from '@angular/material/input';
import { MatButtonModule } from '@angular/material/button';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatTableModule } from '@angular/material/table';
import { MatIconModule } from '@angular/material/icon';
import { MatTooltipModule } from '@angular/material/tooltip';
import { MatCheckboxModule } from '@angular/material/checkbox';
import { MatSlideToggleModule } from '@angular/material/slide-toggle';
import { ApiService } from '../../../core/services/api.service';
import { Exam, Invitation } from '../../../core/models';

@Component({
  selector: 'app-exam-invite',
  standalone: true,
  imports: [
    RouterLink,
    ReactiveFormsModule,
    MatCardModule,
    MatFormFieldModule,
    MatInputModule,
    MatButtonModule,
    MatSnackBarModule,
    MatTableModule,
    MatIconModule,
    MatTooltipModule,
    MatCheckboxModule,
    MatSlideToggleModule,
  ],
  templateUrl: './exam-invite.component.html',
  styleUrl: './exam-invite.component.scss',
})
export class ExamInviteComponent implements OnInit {
  private readonly route = inject(ActivatedRoute);
  private readonly api = inject(ApiService);
  private readonly fb = inject(FormBuilder);
  private readonly snackBar = inject(MatSnackBar);

  examId = '';
  exam: Exam | null = null;
  invitations: Invitation[] = [];
  loading = false;
  updatingCameraIds = new Set<string>();
  displayedColumns = [
    'email',
    'status',
    'attempt',
    'attempts_count',
    'camera',
    'sent_at',
    'link',
    'actions',
  ];

  form = this.fb.group({
    emails: ['', Validators.required],
    require_camera: [false],
  });

  /** El examen ya exige cámara a todos: el ajuste por invitado no aplica. */
  get examRequiresCamera(): boolean {
    return this.exam?.require_camera !== false;
  }

  ngOnInit(): void {
    this.examId = this.route.snapshot.paramMap.get('id')!;
    this.loadExam();
    this.loadInvitations();
  }

  loadExam(): void {
    this.api.getExam(this.examId).subscribe({
      next: (exam) => (this.exam = exam),
      error: () => (this.exam = null),
    });
  }

  loadInvitations(): void {
    this.loading = true;
    this.api.getExamInvitations(this.examId).subscribe({
      next: (items) => {
        this.invitations = items;
        this.loading = false;
      },
      error: (err) => {
        this.loading = false;
        this.snackBar.open(err.error?.detail || 'Error al cargar invitaciones', 'Cerrar', {
          duration: 4000,
        });
      },
    });
  }

  sendInvites(): void {
    const emails = this.form.value.emails!
      .split(',')
      .map((e) => e.trim())
      .filter(Boolean);

    const requireCamera = !this.examRequiresCamera && Boolean(this.form.value.require_camera);

    this.api.inviteToExam(this.examId, emails, requireCamera).subscribe({
      next: () => {
        this.form.reset({ emails: '', require_camera: false });
        this.snackBar.open('Invitaciones enviadas', 'OK', { duration: 3000 });
        this.loadInvitations();
      },
      error: (err) => this.snackBar.open(err.error?.detail || 'Error', 'Cerrar', { duration: 4000 }),
    });
  }

  resendInvitation(invitation: Invitation): void {
    this.api.resendExamInvitation(this.examId, invitation.id).subscribe({
      next: () => {
        this.snackBar.open(`Enlace reenviado a ${invitation.invitee_email}`, 'OK', { duration: 3000 });
        this.loadInvitations();
      },
      error: (err) => this.snackBar.open(err.error?.detail || 'Error al reenviar', 'Cerrar', { duration: 4000 }),
    });
  }

  deleteInvitation(invitation: Invitation): void {
    if (!this.canDelete(invitation)) return;
    if (!confirm(`¿Eliminar la invitación de ${invitation.invitee_email}?`)) return;

    this.api.deleteExamInvitation(this.examId, invitation.id).subscribe({
      next: () => {
        this.snackBar.open('Invitación eliminada', 'OK', { duration: 2000 });
        this.loadInvitations();
      },
      error: (err) => this.snackBar.open(err.error?.detail || 'Error al eliminar', 'Cerrar', { duration: 4000 }),
    });
  }

  toggleInvitationCamera(invitation: Invitation, requireCamera: boolean): void {
    if (!this.canToggleCamera(invitation)) return;
    this.updatingCameraIds.add(invitation.id);
    this.api.updateInvitationCamera(this.examId, invitation.id, requireCamera).subscribe({
      next: (updated) => {
        this.updatingCameraIds.delete(invitation.id);
        invitation.require_camera = updated.require_camera;
        invitation.camera_required = Boolean(updated.require_camera);
        this.snackBar.open(
          updated.require_camera
            ? `${invitation.invitee_email} presentará el examen con cámara`
            : `${invitation.invitee_email} presentará el examen sin cámara`,
          'OK',
          { duration: 3000 }
        );
      },
      error: (err) => {
        this.updatingCameraIds.delete(invitation.id);
        this.snackBar.open(err.error?.detail || 'Error al actualizar la cámara', 'Cerrar', {
          duration: 4000,
        });
        this.loadInvitations();
      },
    });
  }

  canToggleCamera(invitation: Invitation): boolean {
    return (
      !this.examRequiresCamera &&
      invitation.attempt_status !== 'in_progress' &&
      !this.updatingCameraIds.has(invitation.id)
    );
  }

  cameraTooltip(invitation: Invitation): string {
    if (this.examRequiresCamera) return 'El examen exige cámara a todos los invitados';
    if (invitation.attempt_status === 'in_progress') {
      return 'No se puede cambiar mientras el invitado presenta el examen';
    }
    return invitation.require_camera
      ? 'Desactivar cámara obligatoria para este invitado'
      : 'Exigir cámara a este invitado';
  }

  copyLink(link: string): void {
    navigator.clipboard.writeText(link).then(() => {
      this.snackBar.open('Enlace copiado al portapapeles', 'OK', { duration: 2000 });
    });
  }

  canDelete(invitation: Invitation): boolean {
    return !['in_progress', 'submitted', 'timed_out'].includes(invitation.attempt_status);
  }

  statusLabel(status: string): string {
    const labels: Record<string, string> = {
      pending: 'Pendiente',
      sent: 'Enviada',
      started: 'Iniciada',
      completed: 'Completada',
      expired: 'Expirada',
    };
    return labels[status] || status;
  }

  attemptLabel(status: string): string {
    const labels: Record<string, string> = {
      not_started: 'Sin iniciar',
      in_progress: 'En progreso',
      submitted: 'Enviado',
      timed_out: 'Tiempo agotado',
    };
    return labels[status] || status;
  }

  formatDate(value: string | null): string {
    if (!value) return '-';
    return new Date(value).toLocaleString('es-CO');
  }
}
