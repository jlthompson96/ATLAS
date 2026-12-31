import type { Job } from '../generated/events';

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'] as const;

/** How often a job repeats, for the Jobs tab: "every day", "every Friday" or "once". */
export function repeats(job: Pick<Job, 'recurrence' | 'weekday'>): string {
  switch (job.recurrence) {
    case 'once':
      return 'once';
    case 'daily':
      return 'every day';
    case 'weekdays':
      return 'every weekday';
    case 'weekly': {
      const day = job.weekday === undefined ? undefined : DAYS[job.weekday];
      return day === undefined ? 'every week' : `every ${day}`;
    }
    default:
      return 'unknown'; // a newer server's value: say so rather than guess
  }
}

/** What to say when the last run was missed because ATLAS was off; empty when it was not. */
export function missedRun(job: Pick<Job, 'last_status' | 'last_result'>): string {
  if (job.last_status !== 'skipped' && job.last_status !== 'missed') return '';
  return job.last_result ?? 'Missed while ATLAS was off.';
}
