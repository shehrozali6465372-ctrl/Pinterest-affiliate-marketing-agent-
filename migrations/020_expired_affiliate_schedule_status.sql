-- Expired schedules no longer occupy the one-active-schedule-per-account slot.
-- Pending jobs are deliberately preserved; disposition is a separate operator decision.
ALTER TABLE affiliate_publishing_schedules
    DROP CONSTRAINT IF EXISTS affiliate_publishing_schedules_status_check;

ALTER TABLE affiliate_publishing_schedules
    ADD CONSTRAINT affiliate_publishing_schedules_status_check
    CHECK (status IN ('draft', 'active', 'paused', 'completed', 'cancelled', 'expired'));
