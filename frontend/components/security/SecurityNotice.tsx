import React from 'react';
import { AlertCircle } from 'lucide-react';

/** An error message that stays readable on both the light page and the dark dialogs. */
export default function SecurityNotice({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <div
      role="alert"
      className="flex items-start space-x-2 p-3 rounded-xl border border-rose-200 bg-rose-50 text-sm text-rose-800"
    >
      <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
      <span>{message}</span>
    </div>
  );
}
