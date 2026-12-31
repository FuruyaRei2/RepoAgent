BEGIN;

CREATE TABLE IF NOT EXISTS users (
    user_id UUID PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 旧任务没有可靠的所有者信息，保留为 NULL，不自动分配给任何新用户。
ALTER TABLE agent_tasks
    ADD COLUMN IF NOT EXISTS owner_id UUID REFERENCES users(user_id);

CREATE INDEX IF NOT EXISTS ix_tasks_owner_created
    ON agent_tasks(owner_id, created_at DESC);

COMMIT;
