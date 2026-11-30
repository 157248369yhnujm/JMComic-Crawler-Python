import React from 'react';
import { X } from 'lucide-react';
import { dismissToast, useToasts } from '../stores/toastStore';

export const ToastHost: React.FC = () => {
  const toasts = useToasts();

  return (
    <div id="toast-container" className="folio-toast-host" aria-live="polite">
      {toasts.map((item) => (
        <div key={item.id} className={`folio-toast tone-${item.tone}`} role="status">
          <span className="folio-toast-dot" aria-hidden="true" />
          <span className="folio-toast-msg">{item.message}</span>
          <button
            type="button"
            className="folio-toast-close"
            aria-label="关闭通知"
            onClick={() => dismissToast(item.id)}
          >
            <X size={13} />
          </button>
        </div>
      ))}
    </div>
  );
};
