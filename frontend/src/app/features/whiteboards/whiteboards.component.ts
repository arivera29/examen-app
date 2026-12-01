import { DatePipe } from '@angular/common';
import { Component, OnInit, inject } from '@angular/core';
import { FormBuilder, ReactiveFormsModule, Validators } from '@angular/forms';
import { Router } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatCardModule } from '@angular/material/card';
import { MatDialog, MatDialogModule } from '@angular/material/dialog';
import { MatFormFieldModule } from '@angular/material/form-field';
import { MatIconModule } from '@angular/material/icon';
import { MatInputModule } from '@angular/material/input';
import { MatMenuModule } from '@angular/material/menu';
import { MatSnackBar, MatSnackBarModule } from '@angular/material/snack-bar';
import { MatTooltipModule } from '@angular/material/tooltip';
import { ApiService } from '../../core/services/api.service';
import { WhiteboardSummary } from '../../core/models';
import { DeleteWhiteboardDialogComponent } from './delete-whiteboard-dialog.component';

@Component({
  selector: 'app-whiteboards',
  standalone: true,
  imports: [
    DatePipe,
    ReactiveFormsModule,
    MatButtonModule,
    MatCardModule,
    MatDialogModule,
    MatFormFieldModule,
    MatIconModule,
    MatInputModule,
    MatMenuModule,
    MatSnackBarModule,
    MatTooltipModule,
  ],
  templateUrl: './whiteboards.component.html',
  styleUrl: './whiteboards.component.scss',
})
export class WhiteboardsComponent implements OnInit {
  private readonly api = inject(ApiService);
  private readonly fb = inject(FormBuilder);
  private readonly router = inject(Router);
  private readonly dialog = inject(MatDialog);
  private readonly snackBar = inject(MatSnackBar);

  whiteboards: WhiteboardSummary[] = [];
  loading = true;
  creating = false;
  renamingId: string | null = null;

  renameForm = this.fb.nonNullable.group({
    name: ['', [Validators.required, Validators.maxLength(255)]],
  });

  ngOnInit(): void {
    this.load();
  }

  load(): void {
    this.loading = true;
    this.api.getWhiteboards().subscribe({
      next: (whiteboards) => {
        this.whiteboards = whiteboards;
        this.loading = false;
      },
      error: (err) => {
        this.loading = false;
        this.showError(err, 'No se pudieron cargar las pizarras');
      },
    });
  }

  /** Crea una pizarra con un nombre genérico y la abre de inmediato; se puede renombrar después. */
  create(): void {
    if (this.creating) return;
    this.creating = true;
    this.api.createWhiteboard({ name: this.nextGenericName(), background_color: '#ffffff' }).subscribe({
      next: (whiteboard) => {
        this.creating = false;
        this.router.navigate(['/dashboard/whiteboards', whiteboard.id]);
      },
      error: (err) => {
        this.creating = false;
        this.showError(err, 'No se pudo crear la pizarra');
      },
    });
  }

  /** "Pizarra sin título", o "Pizarra sin título N" si ya existe ese nombre. */
  private nextGenericName(): string {
    const base = 'Pizarra sin título';
    const names = new Set(this.whiteboards.map((w) => w.name.trim().toLowerCase()));
    if (!names.has(base.toLowerCase())) return base;
    let n = 2;
    while (names.has(`${base} ${n}`.toLowerCase())) n++;
    return `${base} ${n}`;
  }

  open(whiteboard: WhiteboardSummary): void {
    if (this.renamingId) return;
    this.router.navigate(['/dashboard/whiteboards', whiteboard.id]);
  }

  startRename(whiteboard: WhiteboardSummary): void {
    this.renamingId = whiteboard.id;
    this.renameForm.reset({ name: whiteboard.name });
  }

  cancelRename(): void {
    this.renamingId = null;
  }

  saveRename(whiteboard: WhiteboardSummary): void {
    if (this.renameForm.invalid) return;
    const name = this.renameForm.getRawValue().name.trim();
    if (!name || name === whiteboard.name) {
      this.renamingId = null;
      return;
    }
    this.api.updateWhiteboard(whiteboard.id, { name }).subscribe({
      next: () => {
        this.renamingId = null;
        this.snackBar.open('Pizarra renombrada', 'OK', { duration: 2000 });
        this.load();
      },
      error: (err) => this.showError(err, 'No se pudo renombrar la pizarra'),
    });
  }

  duplicate(whiteboard: WhiteboardSummary): void {
    this.api.duplicateWhiteboard(whiteboard.id).subscribe({
      next: () => {
        this.snackBar.open('Pizarra duplicada', 'OK', { duration: 2000 });
        this.load();
      },
      error: (err) => this.showError(err, 'No se pudo duplicar la pizarra'),
    });
  }

  confirmDelete(whiteboard: WhiteboardSummary): void {
    this.dialog
      .open(DeleteWhiteboardDialogComponent, { data: { name: whiteboard.name }, width: '420px' })
      .afterClosed()
      .subscribe((confirmed) => {
        if (!confirmed) return;
        this.api.deleteWhiteboard(whiteboard.id).subscribe({
          next: () => {
            this.whiteboards = this.whiteboards.filter((w) => w.id !== whiteboard.id);
            this.snackBar.open('Pizarra eliminada', 'OK', { duration: 2000 });
          },
          error: (err) => this.showError(err, 'No se pudo eliminar la pizarra'),
        });
      });
  }

  private showError(err: { error?: { detail?: unknown } }, fallback: string): void {
    const detail = err.error?.detail;
    this.snackBar.open(typeof detail === 'string' ? detail : fallback, 'Cerrar', { duration: 4000 });
  }
}
