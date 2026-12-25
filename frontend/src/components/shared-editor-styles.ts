import { css } from 'lit';

/** Shared base form styles across all Lovelace card editors. */
export const sharedEditorStyles = css`
  :host {
    display: block;
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
    color: var(--primary-text-color, #e1e7ec);
  }

  .editor-container {
    display: flex;
    flex-direction: column;
    gap: 16px;
    padding: 12px 4px;
  }

  .form-row {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }

  .form-label {
    font-size: 0.88rem;
    font-weight: 500;
    color: var(--secondary-text-color, #9ca3af);
  }

  .form-input,
  .form-select {
    background: var(--input-idle-line-color, rgba(255, 255, 255, 0.08));
    color: var(--primary-text-color, #ffffff);
    border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.15));
    border-radius: 8px;
    padding: 10px 12px;
    font-size: 0.92rem;
    box-sizing: border-box;
    width: 100%;
    outline: none;
    transition: border-color 0.15s;
  }

  .form-input:focus,
  .form-select:focus {
    border-color: var(--primary-color, #38bdf8);
  }

  .form-select {
    color-scheme: dark;
  }
  .form-select optgroup {
    background: var(--card-background-color, var(--ha-card-background, #1e293b));
    color: var(--secondary-text-color, #9ca3af);
  }
  .form-select option {
    background: var(--card-background-color, var(--ha-card-background, #1e293b));
    color: var(--primary-text-color, #ffffff);
  }

  .checkbox-group {
    display: flex;
    flex-direction: column;
    gap: 8px;
    background: rgba(255, 255, 255, 0.02);
    border: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
    border-radius: 8px;
    padding: 12px;
  }

  .checkbox-item {
    display: flex;
    align-items: center;
    gap: 10px;
    cursor: pointer;
    font-size: 0.88rem;
    color: var(--primary-text-color, #f1f5f9);
  }

  .checkbox-item input[type='checkbox'] {
    width: 16px;
    height: 16px;
    cursor: pointer;
    accent-color: var(--primary-color, #38bdf8);
  }

  .section-title {
    font-size: 0.85rem;
    font-weight: 600;
    color: var(--primary-color, #38bdf8);
    margin-top: 4px;
  }

  .helper-text {
    font-size: 0.75rem;
    color: var(--secondary-text-color, #9ca3af);
  }
`;

/** Dispatch a standard Home Assistant Lovelace `config-changed` event. */
export function fireConfigChanged<T>(target: EventTarget, config: T): void {
  target.dispatchEvent(
    new CustomEvent('config-changed', {
      detail: { config },
      bubbles: true,
      composed: true
    })
  );
}
