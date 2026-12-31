-- 生成一个新的演示任务，每次运行都会获得独立的 ID。
INSERT INTO agent_tasks (task_id, repo_id, question)
VALUES (gen_random_uuid(), 'local', '哪个函数负责扫描仓库？')
RETURNING task_id AS demo_id \gset

UPDATE agent_tasks SET status = 'running'
WHERE task_id = :'demo_id' AND status = 'queued'
RETURNING task_id, status;

UPDATE agent_tasks
SET status = 'succeeded',
    -- 让 SQL 和 Python 课程的结果都能按 AgentResponse 读取。
    result = jsonb_build_object(
        'request_id', replace(task_id::text, '-', ''),
        'repo_id', repo_id,
        'commit', NULL,
        'cache_hit', true,
        'skipped_files', 0,
        'answer', 'scan_repository',
        'steps', 0,
        'usage', jsonb_build_object(
            'prompt_tokens', 0, 'completion_tokens', 0, 'total_tokens', 0
        )
    )
WHERE task_id = :'demo_id' AND status = 'running'
RETURNING task_id, status, result->>'answer' AS answer;
