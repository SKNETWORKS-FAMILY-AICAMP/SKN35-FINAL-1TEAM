-- Apply to existing PostgreSQL databases before deploying the team delete API.
-- Teams are soft-deleted; a deleted team's name can be reused in the same project.
BEGIN;
ALTER TABLE project_team ADD COLUMN is_deleted yn NOT NULL DEFAULT 'N';
ALTER TABLE project_team DROP CONSTRAINT uq_project_team_project_name;
CREATE UNIQUE INDEX uq_project_team_project_name
    ON project_team (project_id, name) WHERE is_deleted = 'N';
COMMIT;
