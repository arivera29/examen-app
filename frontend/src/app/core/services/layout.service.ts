import { Injectable, signal } from '@angular/core';

const SIDENAV_STORAGE_KEY = 'layout-sidenav-open';

/** Estado del layout principal: menú lateral visible y modo enfoque (pantalla completa del contenido). */
@Injectable({ providedIn: 'root' })
export class LayoutService {
  readonly sidenavOpen = signal(readBoolean(SIDENAV_STORAGE_KEY, true));
  /** Oculta el menú lateral y la barra superior para dar todo el espacio al contenido. */
  readonly focusMode = signal(false);

  toggleSidenav(): void {
    const next = !this.sidenavOpen();
    this.sidenavOpen.set(next);
    try {
      localStorage.setItem(SIDENAV_STORAGE_KEY, String(next));
    } catch {
      // El almacenamiento local es opcional.
    }
  }

  setFocusMode(value: boolean): void {
    this.focusMode.set(value);
  }

  toggleFocusMode(): void {
    this.focusMode.update((value) => !value);
  }
}

function readBoolean(key: string, fallback: boolean): boolean {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : raw === 'true';
  } catch {
    return fallback;
  }
}
