"""Daily brief and its follow-ups: `notify`, `summary`, `briefstats`, `dedupe`."""

from __future__ import annotations

from typing import Optional

import typer
from rich.table import Table

from jobwright.cli._common import _configure_logging, bootstrap, console


def notify(
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="Build and preview the message without sending or marking jobs.",
    ),
    status_file: Optional[str] = typer.Option(
        None, "--status-file",
        help="Append 'notify_sent N' / 'notify_skipped <reason>' / 'notify_failed <error>' to this file.",
    ),
) -> None:
    """Send a WhatsApp digest of newly prepared jobs (deduped one-shot per job)."""
    bootstrap()
    from jobwright.notify import SendUncertain, run_notify

    def _status(line: str) -> None:
        if status_file:
            with open(status_file, "a", encoding="utf-8") as fh:
                fh.write(line.replace("\n", " ")[:300] + "\n")

    try:
        result = run_notify(dry_run=dry_run, run_healthy=_run_healthy(status_file))
    except SendUncertain as e:
        # May have been delivered: jobs stay marked (never resent automatically).
        console.print(f"[yellow]Delivery uncertain:[/yellow] {e}")
        _status(f"notify_uncertain {e}")
        raise typer.Exit(code=1)
    except (ValueError, RuntimeError) as e:
        console.print(f"[red]Delivery failed:[/red] {e}")
        _status(f"notify_failed {type(e).__name__}: {e}")
        raise typer.Exit(code=1)
    except Exception as e:  # noqa: BLE001 - any crash must reach the status line and the ops report
        console.print(f"[red]Notify crashed:[/red] {type(e).__name__}: {e}")
        _status(f"notify_failed {type(e).__name__}: {e}")
        raise typer.Exit(code=1)

    if result.get("quiet_day") and not result.get("dry_run"):
        console.print(f"[green]Quiet day:[/green] {result['message']}")
        _status("notify_sent 0 (quiet-day note)")
        return
    if result.get("skipped"):
        console.print(f"[yellow]Nothing to send:[/yellow] {result.get('reason', 'no new jobs')}")
        _status(f"notify_skipped {result.get('reason', 'no new jobs')}")
        return
    if not result.get("dry_run"):
        paused_note = f" (search paused; {result.get('followups', 0)} follow-ups)" if result.get("paused") else ""
        _status(f"notify_sent {result['sent']}{paused_note}")

    if result.get("dry_run"):
        console.print(f"[bold]Preview[/bold] ({len(result['jobs'])} job(s)):\n")
        console.print(result["message"])
        return

    if result.get("paused"):
        console.print(f"[green]Search paused: sent {result.get('followups', 0)} follow-up reminder(s).[/green]")
        return
    console.print(f"[green]Sent {result['sent']} job(s) to WhatsApp.[/green]")
    for j in result["jobs"]:
        console.print(f"  {j['title']} @ {j.get('company') or '?'}  [dim]{j['job_id']}[/dim]")


def _run_healthy(status_file: str | None) -> bool:
    """False when today's brief status shows the pipeline failed, timed out or was skipped.

    Only the scheduled brief passes --status-file; without one (a manual
    notify) the run is taken as healthy.
    """
    if not status_file:
        return True
    from pathlib import Path as _Path

    from jobwright.ops import _pipeline_rc, _read_status

    status = _read_status(_Path(status_file))
    if any(s.startswith(("preflight_failed", "timeout", "pipeline_locked")) for s in status):
        return False
    if _pipeline_rc(status) not in (None, 0):
        return False
    from jobwright.pipeline import read_run_summary

    summary = read_run_summary() or {}
    return not summary.get("errors")  # a failed stage goes to the operator, not a quiet-day note


def summary(
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview each message without sending."),
    days: int = typer.Option(7, "--days", help="How many days the summary covers."),
    force: bool = typer.Option(False, "--force", help="Send even if a summary went out recently."),
) -> None:
    """Weekly WhatsApp summary: every profile, or only the --user one."""
    _configure_logging()
    from jobwright.config import get_active_user_id, load_env
    from jobwright.summary import run_summary_all

    load_env()
    active = get_active_user_id()
    results = run_summary_all([active] if active else None, dry_run=dry_run, days=days, force=force)
    failed = False
    for r in results:
        if r.get("error"):
            failed = True
            console.print(f"[red]{r['user']}: failed[/red] {r['error']}")
        elif r.get("skipped"):
            console.print(f"[yellow]{r['user']}: skipped[/yellow] {r.get('reason', '')}")
        elif r.get("dry_run"):
            console.print(f"[bold]{r['user']}[/bold] (preview)\n{r['message']}\n")
        else:
            console.print(f"[green]{r['user']}: sent[/green]")
    if failed:
        if not dry_run:
            from jobwright.ops import Report, deliver

            errors = [f"{r['user']}: {r['error']}" for r in results if r.get("error")]
            console.print(deliver(Report("weekly-summary", "fail", errors[:5])))
        raise typer.Exit(code=1)


def briefstats_cmd(
    days: int = typer.Option(14, "--days", help="Number of days of brief history to report."),
) -> None:
    """Per-brief scoreboard: precision proxy (advanced / shown) over recent briefs."""
    from jobwright.briefstats import briefstats as compute_briefstats
    from jobwright.config import get_active_user_id

    bootstrap()
    active = get_active_user_id()
    if not active:
        console.print("[red]No active user.[/red] Set one with: jobwright --user <id> briefstats")
        raise typer.Exit(code=1)

    history = compute_briefstats(user=active, days=days)
    if not history:
        console.print(f"[yellow]No brief_items recorded for the last {days} day(s).[/yellow] "
                      "Briefs are recorded when notify sends.")
        return

    table = Table(title=f"Scoreboard (last {days}d)", show_header=True, header_style="bold cyan")
    table.add_column("brief_date", style="bold")
    table.add_column("shown", justify="right")
    table.add_column("applied", justify="right")
    table.add_column("in_progress", justify="right")
    table.add_column("offer", justify="right")
    table.add_column("closed", justify="right")
    table.add_column("untouched", justify="right")
    table.add_column("precision@K", justify="right")
    for r in history:
        table.add_row(
            r["brief_date"],
            str(r["shown"]),
            str(r["applied"]),
            str(r["in_progress"]),
            str(r["offer"]),
            str(r["closed"]),
            str(r["untouched"]),
            f"{r['precision']:.3f}" if r["precision"] is not None else "-",
        )
    console.print(table)
    console.print("\n[dim]precision@K = moved forward (prepare + applied + in_progress + offer) / shown, "
                  "per brief[/dim]")


def metrics_cmd(
    days: int = typer.Option(14, "--days", help="Number of days to show (today included)."),
) -> None:
    """Daily use of the list: sent, quiet notes, applied within 72h, contacts messaged, check-ins, outcomes, sources."""
    from jobwright.config import get_active_user_id
    from jobwright.metrics import daily_metrics, summary_line

    bootstrap()
    if not get_active_user_id():
        console.print("[red]No active user.[/red] Set one with: jobwright --user <id> metrics")
        raise typer.Exit(code=1)
    rows = daily_metrics(days=max(1, days))
    table = Table(title=f"Daily metrics (last {days}d)", show_header=True, header_style="bold cyan")
    for col, justify in (("date", "left"), ("list", "right"), ("quiet", "right"), ("applied<72h", "right"),
                         ("messaged", "right"), ("check-ins", "right"), ("outcomes", "right"),
                         ("new jobs by source", "left")):
        table.add_column(col, justify=justify)
    for r in rows:
        sources = ", ".join(f"{k} {v}" for k, v in r["new_jobs"].items()) or "0"
        table.add_row(r["date"], str(r["list_sent"]), "yes" if r["quiet_note"] else "", str(r["applied_72h"]),
                      str(r["contacts_messaged"]), str(r["checkin_answers"]), str(r["outcomes"]), sources)
    console.print(table)
    console.print(f"[dim]{summary_line(days=7)}[/dim]")


def dedupe(
    apply_changes: bool = typer.Option(
        False, "--apply", help="Close duplicates and tombstone their URLs (default: preview only).",
    ),
    dry_run: bool = typer.Option(True, "--dry-run", help="Preview duplicate groups (the default)."),
) -> None:
    """Find duplicate open jobs; keep the best card per group, close the rest as duplicates."""
    bootstrap()
    from jobwright.database import get_connection
    from jobwright.discovery.dedupe import collapse_duplicates

    out = collapse_duplicates(get_connection(), apply=apply_changes)
    for group in out["groups"]:
        keeper = group["keeper"]
        console.print(
            f"\n[bold]{keeper['title']}[/bold] @ {keeper['company'] or '?'}  "
            f"[dim]({group['match']} match, {len(group['losers']) + 1} cards)[/dim]"
        )
        console.print(
            f"  [green]keep[/green]   {keeper['job_id']}  {keeper['funnel_stage'] or 'backlog'}  "
            f"fit {keeper['fit_score'] if keeper['fit_score'] is not None else '-'}  {keeper['location'] or ''}"
        )
        for loser in group["losers"]:
            tag = f"[yellow]keep ({loser['blocked']})[/yellow]" if loser["blocked"] else "[red]close[/red]"
            console.print(
                f"  {tag}  {loser['job_id']}  {loser['funnel_stage'] or 'backlog'}  "
                f"fit {loser['fit_score'] if loser['fit_score'] is not None else '-'}  {loser['location'] or ''}"
            )
    verb = "Closed" if apply_changes else "Would close"
    console.print(
        f"\n{out['group_count']} duplicate group(s), {out['duplicates']} extra card(s). "
        f"{verb} {out['closed'] if apply_changes else out['duplicates'] - len(out['blocked'])}; "
        f"{len(out['blocked'])} left open (applied or added by hand)."
    )
    if not apply_changes:
        console.print("[dim]Preview only. Re-run with --apply to close duplicates.[/dim]")


def expire(
    apply_changes: bool = typer.Option(
        False, "--apply", help="Write the changes (default: preview only).",
    ),
    slim: bool = typer.Option(
        False, "--slim", help="Instead: drop the description text of expired / duplicate jobs nobody opened.",
    ),
) -> None:
    """Close untouched Backlog jobs (10+ days old, or unscored after 3 days); preview by default."""
    bootstrap()
    from jobwright.database import get_connection
    from jobwright.discovery.expiry import UNSCORED_EXPIRE_DAYS, expire_stale_backlog, slim_closed

    if slim:
        out = slim_closed(get_connection(), apply=apply_changes)
        verb = "Dropped" if apply_changes else "Would drop"
        console.print(f"{verb} the description text of {out['rows']} closed job(s), about {out['mb']} MB.")
        if apply_changes:
            console.print("[dim]Run `jobwright --user <id> ops compact` to give the space back to the disk.[/dim]")
        else:
            console.print("[dim]Preview only. Re-run with --slim --apply to write.[/dim]")
        return
    out = expire_stale_backlog(get_connection(), apply=apply_changes)
    for job in out["jobs"][:20]:
        console.print(
            f"  {job.get('job_id') or '?'}  {(job.get('discovered_at') or '')[:10]}  "
            f"fit {job['fit_score'] if job.get('fit_score') is not None else '-'}  "
            f"{job.get('title') or '?'} @ {job.get('company') or '?'}"
        )
    if len(out["jobs"]) > 20:
        console.print(f"  [dim]... and {len(out['jobs']) - 20} more[/dim]")
    verb = "Closed" if apply_changes else "Would close"
    n = out["closed"] if apply_changes else out["candidates"]
    console.print(f"\n{verb} {n} untouched backlog job(s) (outcome expired): older than {out['days']} days, "
                  f"or unscored after {UNSCORED_EXPIRE_DAYS} days ({out['unscored']}).")
    if not apply_changes:
        console.print("[dim]Preview only. Re-run with --apply to close them (restore by moving back to Backlog).[/dim]")
