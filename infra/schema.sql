CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id UUID PRIMARY KEY,
    repo_id TEXT NOT NULL,
    question TEXT NOT NULL CHECK (length(trim(question)) > 0),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    result JSONB,
    error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (
        (status IN ('queued', 'running') AND result IS NULL AND error IS NULL)
        OR (status = 'succeeded' AND result IS NOT NULL
            AND jsonb_typeof(result) = 'object' AND error IS NULL)
        OR (status = 'failed' AND result IS NULL AND error IS NOT NULL)
    )
);
