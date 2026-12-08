-- Only the V2 server connects to these legacy tables using PostgreSQL.
alter table public.audit_events enable row level security;
alter table public.order_intents enable row level security;
alter table public.positions enable row level security;
alter table public.schema_migrations enable row level security;
alter table public.state enable row level security;
alter table public.trades enable row level security;
revoke all on table public.audit_events, public.order_intents, public.positions,
    public.schema_migrations, public.state, public.trades from public, anon, authenticated;

create schema paperdesk;
revoke all on schema paperdesk from public, anon, authenticated;
create table paperdesk.snapshots (
    created_at timestamptz primary key,
    digest text not null check (digest ~ '^[0-9a-f]{64}$'),
    payload bytea not null check (octet_length(payload) between 1 and 8000000),
    check (digest = encode(sha256(payload), 'hex'))
);
alter table paperdesk.snapshots enable row level security;
revoke all on table paperdesk.snapshots from public, anon, authenticated;
