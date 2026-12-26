import { css } from 'lit';

/** Shared expandable diagnostics drawer & pill styles for status and system cards. */
export const diagnosticsStyles = css`
  .diagnostics-section {
    border-top: 1px solid var(--divider-color, rgba(255, 255, 255, 0.08));
    padding-top: 8px;
  }

  .diagnostics-toggle-btn {
    width: 100%;
    background: none;
    border: none;
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 4px 2px;
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--secondary-text-color, #94a3b8);
    cursor: pointer;
    text-align: left;
  }

  .diagnostics-toggle-btn:hover {
    color: var(--primary-text-color, #ffffff);
  }

  .diagnostics-drawer {
    display: flex;
    flex-direction: column;
    gap: 8px;
    padding-top: 8px;
    animation: fadeIn 0.15s ease-in-out;
  }

  @keyframes fadeIn {
    from {
      opacity: 0;
      transform: translateY(-4px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  .diag-pills {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }

  .diag-pill {
    display: inline-flex;
    align-items: baseline;
    flex-wrap: wrap;
    gap: 4px;
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 6px;
    padding: 4px 9px;
    font-size: 0.76rem;
    line-height: 1.3;
    max-width: 100%;
    box-sizing: border-box;
  }

  .diag-label {
    color: var(--secondary-text-color, #94a3b8);
    font-weight: 500;
  }

  .diag-value {
    font-weight: 600;
    color: var(--primary-text-color, #f1f5f9);
    word-break: break-word;
  }
`;
