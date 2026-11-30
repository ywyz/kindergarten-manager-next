/**
 * UI-only document undo history for the daily editor.
 *
 * Native Ctrl+Z is never intercepted inside a text control; this history is
 * used only when focus is outside an editable element and the shell dispatches
 * the optional `kgm-request-undo` event.  Snapshots contain only the current
 * editor's form/raw/materials/source-selection state and are never uploaded.
 */
export function cloneUndoDocument<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

export function undoSnapshotEquals(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}
