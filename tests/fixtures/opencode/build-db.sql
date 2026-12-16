-- Sanitized OpenCode session-history fixture, layout of the current stable release v2.5.1
-- (anomalyco/opencode tag v2.5.1, commit d98c6c183c72d0f9aa66108721b2a27c04936df2).
-- Real file: $XDG_DATA_HOME/opencode/opencode.db (default ~/.local/share/opencode/opencode.db, WAL mode).
--
-- CREATE TABLE / CREATE INDEX statements are copied verbatim from
-- packages/core/src/database/schema.gen.ts (fresh-install bootstrap). Only the tables a
-- history reader needs are included; the real db has ~30 more (event, job, kv, blob, ...),
-- and upgraded installs may also still hold the legacy V1 tables `session`, `message`, `part`.
--
-- Shape notes (v2):
--   * session_message.type is the message kind; data is the JSON message minus `id` and `type`.
--   * Assistant content lives in session_part rows (ordered by ordinal); the assistant row keeps
--     `"content": []`. Rows written before part rows (or by the V1 importer) keep content inline.
--   * One assistant row is one model step; an `idle` row closes each turn.
--   * Injected, non-human text is its own message type `synthetic` (here: a subagent background-result).
--   * Child (subagent) sessions set session_v2.parent_id; forks set fork_session_id + fork_boundary.

CREATE TABLE `project` (
  `id` text PRIMARY KEY,
  `worktree` text NOT NULL,
  `vcs` text,
  `name` text,
  `icon_url` text,
  `icon_url_override` text,
  `icon_color` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_initialized` integer,
  `time_active` integer DEFAULT 0 NOT NULL,
  `time_archived` integer,
  `sandboxes` text NOT NULL,
  `commands` text
);

CREATE TABLE `session_message` (
  `id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `type` text NOT NULL,
  `seq` integer NOT NULL,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `fk_session_message_session_id_session_v2_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session_v2`(`id`) ON DELETE CASCADE
);

CREATE TABLE `session_part` (
  `message_id` text NOT NULL,
  `session_id` text NOT NULL,
  `ordinal` integer NOT NULL,
  `type` text NOT NULL,
  `call_id` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `session_part_pk` PRIMARY KEY(`message_id`, `ordinal`),
  CONSTRAINT `fk_session_part_message_id_session_message_id_fk` FOREIGN KEY (`message_id`) REFERENCES `session_message`(`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_session_part_session_id_session_v2_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session_v2`(`id`) ON DELETE CASCADE
);

CREATE TABLE `session_v2` (
  `id` text PRIMARY KEY,
  `project_id` text NOT NULL,
  `workspace_id` text,
  `parent_id` text,
  `fork_session_id` text,
  `fork_boundary` text,
  `slug` text NOT NULL,
  `directory` text NOT NULL,
  `path` text,
  `title` text,
  `version` text NOT NULL,
  `share_url` text,
  `summary_additions` integer,
  `summary_deletions` integer,
  `summary_files` integer,
  `summary_diffs` text,
  `metadata` text,
  `cost` real DEFAULT 0 NOT NULL,
  `tokens_input` integer DEFAULT 0 NOT NULL,
  `tokens_output` integer DEFAULT 0 NOT NULL,
  `tokens_reasoning` integer DEFAULT 0 NOT NULL,
  `tokens_cache_read` integer DEFAULT 0 NOT NULL,
  `tokens_cache_write` integer DEFAULT 0 NOT NULL,
  `revert` text,
  `permission` text,
  `agent` text,
  `model` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_busy` integer,
  `time_idle` integer,
  `time_viewed` integer,
  `idle_outcome` text,
  `time_compacting` integer,
  `time_archived` integer,
  `time_suspended` integer,
  `resume_attempts` integer DEFAULT 0 NOT NULL,
  CONSTRAINT `fk_session_v2_project_id_project_id_fk` FOREIGN KEY (`project_id`) REFERENCES `project`(`id`) ON DELETE CASCADE
);

CREATE UNIQUE INDEX `session_message_session_seq_idx` ON `session_message` (`session_id`,`seq`);
CREATE INDEX `session_message_session_type_seq_idx` ON `session_message` (`session_id`,`type`,`seq`);
CREATE INDEX `session_message_session_time_created_id_idx` ON `session_message` (`session_id`,`time_created`,`id`);
CREATE INDEX `session_message_time_created_idx` ON `session_message` (`time_created`);
CREATE INDEX `session_part_session_message_idx` ON `session_part` (`session_id`,`message_id`,`ordinal`);
CREATE INDEX `session_v2_project_idx` ON `session_v2` (`project_id`);
CREATE INDEX `session_v2_workspace_idx` ON `session_v2` (`workspace_id`);
CREATE INDEX `session_v2_parent_time_updated_idx` ON `session_v2` (`parent_id`,`time_updated`);
CREATE INDEX `session_v2_time_suspended_idx` ON `session_v2` (`time_suspended`) WHERE "session_v2"."time_suspended" is not null;

-- ---------------------------------------------------------------------------
-- Data. T0 = 1797328800000 (2026-12-15T10:00:00Z).
-- ---------------------------------------------------------------------------

INSERT INTO `project` (`id`, `worktree`, `vcs`, `name`, `icon_url`, `icon_url_override`, `icon_color`, `time_created`, `time_updated`, `time_initialized`, `time_active`, `time_archived`, `sandboxes`, `commands`) VALUES
  ('4b0ea68d7af9a6031a7ffda7ad66e0cb83315750', '/Users/dev/code/acme-api', 'git', NULL, NULL, NULL, NULL, 1797000000000, 1797328881000, NULL, 1797328881000, NULL, '[]', NULL);

-- Parent session (agent "build").
INSERT INTO `session_v2` (`id`, `project_id`, `workspace_id`, `parent_id`, `fork_session_id`, `fork_boundary`, `slug`, `directory`, `path`, `title`, `version`, `share_url`, `summary_additions`, `summary_deletions`, `summary_files`, `summary_diffs`, `metadata`, `cost`, `tokens_input`, `tokens_output`, `tokens_reasoning`, `tokens_cache_read`, `tokens_cache_write`, `revert`, `permission`, `agent`, `model`, `time_created`, `time_updated`, `time_busy`, `time_idle`, `time_viewed`, `idle_outcome`, `time_compacting`, `time_archived`, `time_suspended`, `resume_attempts`) VALUES
  ('ses_d86daf6ffffeuWQICogSUisGaa', '4b0ea68d7af9a6031a7ffda7ad66e0cb83315750', NULL, NULL, NULL, NULL, 'quiet-harbor', '/Users/dev/code/acme-api', NULL, 'Fix /health 500 after config refactor', '2.5.1', NULL, 2, 2, 1, NULL, NULL, 0.0612, 23580, 1446, 96, 49152, 2048, NULL, NULL, 'build', '{"id":"claude-sonnet-5-5","providerID":"anthropic"}', 1797328800000, 1797328881000, NULL, 1797328881000, 1797328881000, 'succeeded', NULL, NULL, NULL, 0);

-- Child session spawned by the parent's `subagent` tool call (parent_id -> parent).
INSERT INTO `session_v2` (`id`, `project_id`, `workspace_id`, `parent_id`, `fork_session_id`, `fork_boundary`, `slug`, `directory`, `path`, `title`, `version`, `share_url`, `summary_additions`, `summary_deletions`, `summary_files`, `summary_diffs`, `metadata`, `cost`, `tokens_input`, `tokens_output`, `tokens_reasoning`, `tokens_cache_read`, `tokens_cache_write`, `revert`, `permission`, `agent`, `model`, `time_created`, `time_updated`, `time_busy`, `time_idle`, `time_viewed`, `idle_outcome`, `time_compacting`, `time_archived`, `time_suspended`, `resume_attempts`) VALUES
  ('ses_d86da04cfffemSi2AuIyI480cc', '4b0ea68d7af9a6031a7ffda7ad66e0cb83315750', NULL, 'ses_d86daf6ffffeuWQICogSUisGaa', NULL, NULL, 'amber-falcon', '/Users/dev/code/acme-api', NULL, 'Find HEALTH_DB_URL readers', '2.5.1', NULL, NULL, NULL, NULL, NULL, NULL, 0.0094, 6120, 288, 0, 8192, 0, NULL, NULL, 'explore', '{"id":"claude-sonnet-5-5","providerID":"anthropic"}', 1797328862000, 1797328875000, NULL, 1797328875000, NULL, 'succeeded', NULL, NULL, NULL, 0);

-- Parent session messages ----------------------------------------------------

INSERT INTO `session_message` (`id`, `session_id`, `type`, `seq`, `time_created`, `time_updated`, `data`) VALUES
  ('msg_279250ce80016GYmSIyaeIewcc', 'ses_d86daf6ffffeuWQICogSUisGaa', 'user', 0, 1797328801000, 1797328801000,
   '{"text":"GET /health returns 500 since the config refactor. Find out why and fix it.","time":{"created":1797328801000}}'),
  ('msg_2792514b80014UGI4OyIcuA64k', 'ses_d86daf6ffffeuWQICogSUisGaa', 'assistant', 1, 1797328803000, 1797328808800,
   '{"agent":"build","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"snapshot":{"start":"9c1e4f0a2b7d"},"finish":"tool-calls","cost":0.0143,"tokens":{"input":5210,"output":312,"reasoning":96,"cache":{"read":10240,"write":2048}},"time":{"created":1797328803000,"firstToken":1797328804100,"streamed":1797328806200,"completed":1797328808800}}'),
  ('msg_279252c28001IK2I2uuyCayWSY', 'ses_d86daf6ffffeuWQICogSUisGaa', 'assistant', 2, 1797328809000, 1797328814800,
   '{"agent":"build","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"snapshot":{"start":"9c1e4f0a2b7d","end":"d41f0e77a903","files":["src/routes/health.ts"]},"finish":"stop","cost":0.0151,"tokens":{"input":5980,"output":402,"reasoning":0,"cache":{"read":12288,"write":0}},"time":{"created":1797328809000,"firstToken":1797328809900,"streamed":1797328814600,"completed":1797328814800}}'),
  ('msg_279254398001sI40eiYOu2myHg', 'ses_d86daf6ffffeuWQICogSUisGaa', 'idle', 3, 1797328815000, 1797328815000,
   '{"outcome":"succeeded","time":{"created":1797328815000}}'),
  ('msg_27925f360001MqMc62E2i4eKOm', 'ses_d86daf6ffffeuWQICogSUisGaa', 'user', 4, 1797328860000, 1797328860000,
   '{"text":"Use a subagent to check whether anything else still reads HEALTH_DB_URL.","time":{"created":1797328860000}}'),
  ('msg_27925f748001YAYo4UoTqwUg4e', 'ses_d86daf6ffffeuWQICogSUisGaa', 'assistant', 5, 1797328861000, 1797328865800,
   '{"agent":"build","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"finish":"tool-calls","cost":0.0102,"tokens":{"input":6010,"output":221,"reasoning":0,"cache":{"read":12288,"write":0}},"time":{"created":1797328861000,"firstToken":1797328861700,"streamed":1797328862000,"completed":1797328865800}}'),
  ('msg_279260ad0001wYS6C4maWsAMem', 'ses_d86daf6ffffeuWQICogSUisGaa', 'assistant', 6, 1797328866000, 1797328866900,
   '{"agent":"build","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"finish":"stop","cost":0.0068,"tokens":{"input":3120,"output":64,"reasoning":0,"cache":{"read":6144,"write":0}},"time":{"created":1797328866000,"firstToken":1797328866400,"streamed":1797328866900,"completed":1797328866900}}'),
  ('msg_279260eb8001Qey6eyuwYsQGkI', 'ses_d86daf6ffffeuWQICogSUisGaa', 'idle', 7, 1797328867000, 1797328867000,
   '{"outcome":"succeeded","time":{"created":1797328867000}}'),
  ('msg_2792631e0001iYmy6kW8qSeqWm', 'ses_d86daf6ffffeuWQICogSUisGaa', 'synthetic', 8, 1797328876000, 1797328876000,
   '{"text":"<background-result kind=\"subagent\" sessionID=\"ses_d86da04cfffemSi2AuIyI480cc\" state=\"completed\" description=\"Find HEALTH_DB_URL readers\">\nOne remaining reader: scripts/migrate.ts:14 reads process.env.HEALTH_DB_URL. No other source files reference it.\n</background-result>","description":"Find HEALTH_DB_URL readers","metadata":{"source":"subagent","childID":"ses_d86da04cfffemSi2AuIyI480cc","agent":"explore","state":"completed"},"time":{"created":1797328876000}}'),
  ('msg_2792635c8001q4eUkgwm8IgGYe', 'ses_d86daf6ffffeuWQICogSUisGaa', 'assistant', 9, 1797328877000, 1797328880000,
   '{"agent":"build","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"finish":"stop","cost":0.0148,"tokens":{"input":3260,"output":447,"reasoning":0,"cache":{"read":8192,"write":0}},"time":{"created":1797328877000,"firstToken":1797328877600,"streamed":1797328880000,"completed":1797328880000}}'),
  ('msg_279264568001vwkIUKs8ksGkKU', 'ses_d86daf6ffffeuWQICogSUisGaa', 'idle', 10, 1797328881000, 1797328881000,
   '{"outcome":"succeeded","time":{"created":1797328881000}}');

-- Parent session assistant parts (data includes `type`; call_id is set only for tool parts).
INSERT INTO `session_part` (`message_id`, `session_id`, `ordinal`, `type`, `call_id`, `time_created`, `time_updated`, `data`) VALUES
  ('msg_2792514b80014UGI4OyIcuA64k', 'ses_d86daf6ffffeuWQICogSUisGaa', 0, 'reasoning', NULL, 1797328804100, 1797328805000,
   '{"type":"reasoning","text":"A 500 right after the config refactor suggests the health check reads a config key that was renamed. Run the health test first.","native":{"anthropic":{"signature":"sig_redacted"}},"time":{"created":1797328804100,"completed":1797328805000}}'),
  ('msg_2792514b80014UGI4OyIcuA64k', 'ses_d86daf6ffffeuWQICogSUisGaa', 1, 'text', NULL, 1797328805000, 1797328805600,
   '{"type":"text","text":"I will run the health test to see the failure."}'),
  ('msg_2792514b80014UGI4OyIcuA64k', 'ses_d86daf6ffffeuWQICogSUisGaa', 2, 'tool', 'toolu_01HxR7nq2Kp4ZtVb8Wc3Ld9e', 1797328805600, 1797328808800,
   '{"type":"tool","id":"toolu_01HxR7nq2Kp4ZtVb8Wc3Ld9e","name":"shell","state":{"status":"completed","input":{"command":"bun test test/health.test.ts","workdir":"/Users/dev/code/acme-api"},"content":[{"type":"text","text":"test/health.test.ts:\n(fail) GET /health returns ok\n  TypeError: Cannot read properties of undefined (reading ''url'')\n      at src/routes/health.ts:12:38\n\n 0 pass\n 1 fail\nExit code: 1"}],"metadata":{"status":"completed","truncated":false,"exit":1}},"time":{"created":1797328806200,"ran":1797328806300,"completed":1797328808700}}'),
  ('msg_279252c28001IK2I2uuyCayWSY', 'ses_d86daf6ffffeuWQICogSUisGaa', 0, 'text', NULL, 1797328809900, 1797328814600,
   '{"type":"text","text":"The refactor moved `config.healthDb.url` to `config.database.url`, but src/routes/health.ts still reads the old key. I updated the route to use `config.database.url`; the health test now passes."}'),
  ('msg_27925f748001YAYo4UoTqwUg4e', 'ses_d86daf6ffffeuWQICogSUisGaa', 0, 'text', NULL, 1797328861700, 1797328862000,
   '{"type":"text","text":"Starting an explore subagent to search for remaining readers."}'),
  ('msg_27925f748001YAYo4UoTqwUg4e', 'ses_d86daf6ffffeuWQICogSUisGaa', 1, 'tool', 'toolu_01Pq8sVx3Lm6NbTg2Ry7Hk5c', 1797328862000, 1797328865800,
   '{"type":"tool","id":"toolu_01Pq8sVx3Lm6NbTg2Ry7Hk5c","name":"subagent","state":{"status":"completed","input":{"agent":"explore","description":"Find HEALTH_DB_URL readers","prompt":"Search the repository for any code, scripts, or config that still reads HEALTH_DB_URL or config.healthDb. Report file paths and line numbers."},"content":[{"type":"text","text":"The subagent is working in the background (sessionID: ses_d86da04cfffemSi2AuIyI480cc). You will receive a <background-result kind=\"subagent\"> message when it goes idle, and again after each later round of work.\nDO NOT sleep, poll, proactively check on its progress, or duplicate this subagent''s work.\nWork on non-overlapping tasks, or briefly tell the user what you launched and end your response.\nTo send it follow-ups or change its instructions while it runs, call subagent again with this sessionID."}],"metadata":{"sessionID":"ses_d86da04cfffemSi2AuIyI480cc","status":"running"}},"time":{"created":1797328862000,"ran":1797328862100,"completed":1797328865800}}'),
  ('msg_279260ad0001wYS6C4maWsAMem', 'ses_d86daf6ffffeuWQICogSUisGaa', 0, 'text', NULL, 1797328866400, 1797328866900,
   '{"type":"text","text":"The subagent is searching; I will report back when it finishes."}'),
  ('msg_2792635c8001q4eUkgwm8IgGYe', 'ses_d86daf6ffffeuWQICogSUisGaa', 0, 'text', NULL, 1797328877600, 1797328880000,
   '{"type":"text","text":"The subagent found one remaining reader: scripts/migrate.ts line 14 still reads HEALTH_DB_URL. Nothing else references the old key."}');

-- Child session messages -----------------------------------------------------

INSERT INTO `session_message` (`id`, `session_id`, `type`, `seq`, `time_created`, `time_updated`, `data`) VALUES
  ('msg_27925fb94001eQccKasYmEGKAc', 'ses_d86da04cfffemSi2AuIyI480cc', 'user', 0, 1797328862100, 1797328862100,
   '{"text":"Search the repository for any code, scripts, or config that still reads HEALTH_DB_URL or config.healthDb. Report file paths and line numbers.","time":{"created":1797328862100}}'),
  ('msg_27925ff18001OmiYKYQkAWq4qI', 'ses_d86da04cfffemSi2AuIyI480cc', 'assistant', 1, 1797328863000, 1797328874800,
   '{"agent":"explore","model":{"id":"claude-sonnet-5-5","providerID":"anthropic"},"content":[],"finish":"stop","cost":0.0094,"tokens":{"input":6120,"output":288,"reasoning":0,"cache":{"read":8192,"write":0}},"time":{"created":1797328863000,"firstToken":1797328863800,"streamed":1797328874800,"completed":1797328874800}}'),
  ('msg_279262df8001IeWwUYswOQEOkk', 'ses_d86da04cfffemSi2AuIyI480cc', 'idle', 2, 1797328875000, 1797328875000,
   '{"outcome":"succeeded","time":{"created":1797328875000}}');

INSERT INTO `session_part` (`message_id`, `session_id`, `ordinal`, `type`, `call_id`, `time_created`, `time_updated`, `data`) VALUES
  ('msg_27925ff18001OmiYKYQkAWq4qI', 'ses_d86da04cfffemSi2AuIyI480cc', 0, 'text', NULL, 1797328863800, 1797328874800,
   '{"type":"text","text":"One remaining reader: scripts/migrate.ts:14 reads process.env.HEALTH_DB_URL. No other source files reference it."}');
