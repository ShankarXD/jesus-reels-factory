-- Reels can be handed to Facebook ahead of time with an exact publication time.
alter table publishing_history add column scheduled_for timestamptz;
alter table publishing_history drop constraint publishing_history_state_check;
alter table publishing_history add constraint publishing_history_state_check
  check (state in ('started','uploaded','finishing','scheduled','published','failed','needs_review'));
