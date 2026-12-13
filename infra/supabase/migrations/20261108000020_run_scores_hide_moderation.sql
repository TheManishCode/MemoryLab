-- A score row follows its run's visibility (run_scores_read), so a public run's row was listable through the Data API
-- with the moderator's columns on it: unverified_by, an admin's id, and unverified_reason, the note that admin wrote
-- about the owner's run. Neither is part of a score, and neither was meant for anyone but the moderation screen.
--
-- Column privileges, the same shape used to keep run_ids out of the experiments table: the score columns stay
-- readable to anon and authenticated, the moderation ones do not. The API reads scores through
-- api_private.run_score (security definer, so unaffected) and now returns the score columns only.

revoke select on public.run_scores from anon, authenticated;
grant select (run_id, progress_score, steps, tokens_in, tokens_out, memory_ops, loops, est_cost_usd, verified)
  on public.run_scores to anon, authenticated;
