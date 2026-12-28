/**
 * Turns a failed API call into a message that is safe to show. The backend's own text is never
 * displayed: known messages are mapped to wording kept here, everything else depends on the status.
 */

const KNOWN: [RegExp, string][] = [
  [/^Only the platform owner can create invitations\.$/, 'Only the platform owner can invite users.'],
  [/^This role cannot be assigned by invitation\.$/, 'That role cannot be assigned by invitation.'],
  [/^Only the platform owner can change an owner account\.$/, 'Only the platform owner can change an owner account or its keys.'],
  [/^An API key cannot have permissions its creator lacks\.$/, 'A key cannot have permissions you do not have yourself.'],
  [/^API key scopes must be registered permission names\.$/, 'One of the selected permissions is not valid.'],
  [/^User with email '.*' already exists\.$/, 'An account with this email address already exists.'],
];

const BY_STATUS: Record<number, string> = {
  401: 'Your session has ended. Please sign in again.',
  403: 'You do not have permission to do this.',
  404: 'It was not found. It may have been removed; refresh and try again.',
  409: 'It conflicts with the current state. Refresh and try again.',
  422: 'Some of the information is not valid. Check it and try again.',
  429: 'Too many attempts. Wait a moment and try again.',
};

/** `action` completes "Could not …", for example "load users". */
export function describeApiError(error: unknown, action: string): string {
  const { status, code, message } = (error ?? {}) as { status?: number; code?: string; message?: string };
  const known = status !== undefined && status < 500 && KNOWN.find(([pattern]) => pattern.test(message ?? ''));
  const reason = known
    ? known[1]
    : code === 'NETWORK_ERROR'
      ? 'The server cannot be reached. Check your connection and try again.'
      : (BY_STATUS[status ?? 0] ?? 'Something went wrong on our side. Please try again later.');
  return `Could not ${action}. ${reason}`;
}
