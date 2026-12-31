-- Restricted, read-only business data for the first single-owner preview.
-- Provision the login independently with a secure random password.
GRANT CONNECT ON DATABASE neondb TO north_app;
GRANT USAGE ON SCHEMA public TO north_app;
GRANT SELECT ON public.users, public.user_roles, public.roles, public.tenants,
    public.user_sessions, public.security_events, public.businesses, public.contacts,
    public.leads, public.services TO north_app;
GRANT UPDATE (last_login_at, updated_at) ON public.users TO north_app;
GRANT INSERT ON public.user_sessions, public.security_events TO north_app;
GRANT UPDATE (is_revoked, revoked_at, revocation_reason, updated_at)
    ON public.user_sessions TO north_app;
