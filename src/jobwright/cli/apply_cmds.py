"""`apply` (daily picks, questions, evidence for the person's own Claude) and `answers` (the answer bank)."""

from __future__ import annotations

import json

import typer

from jobwright.cli._common import bootstrap, console

apply_app = typer.Typer(
    help="Daily picks for the person's own Claude, and their questions. Subcommands: pick, veto, provide, "
         "pending, submissions, resume.",
    no_args_is_help=True,
)
answers_app = typer.Typer(help="Saved application answers (attestations are only ever answered from here).")


def _active() -> str | None:
    from jobwright.config import get_active_user_id

    return get_active_user_id()


def _print_picks(result: dict) -> None:
    for reason in result.get("reasons") or []:
        console.print(f"[yellow]{reason}[/yellow]")
    for p in result.get("picks") or []:
        console.print(f"#{p['id']} ({p['number']}) {p['title']} @ {p['company']}  score {p['score']}  "
                      f"applies after {p['apply_after']}")


@apply_app.command("pick")
def apply_pick(no_post: bool = typer.Option(False, "--no-post", help="Do not post to WhatsApp.")) -> None:
    """Choose today's picks and post them with the veto deadline."""
    bootstrap()
    from jobwright.apply import auto

    _print_picks(auto.pick(_active(), post=not no_post))


@apply_app.command("veto")
def apply_veto(
    target: str = typer.Argument(..., help="Pick id, or 'all'. With --number: the number in the latest message."),
    number: bool = typer.Option(False, "--number", "-n", help="TARGET is the number from the picks message."),
    by: str = typer.Option("cli", "--by", help="Who vetoed (cli, whatsapp, dashboard)."),
) -> None:
    """Skip a planned application before its apply time ("skip 2" / "skip all")."""
    bootstrap()
    from jobwright.apply.auto import VetoError, veto

    try:
        rows = veto(target, by=by, number=number)
    except VetoError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    for r in rows:
        console.print(f"[green]Skipped[/green] {r['number']}. {r['title']} @ {r['company']}")


@apply_app.command("provide")
def apply_provide(
    pending_id: str = typer.Argument(..., help="Ref from the WhatsApp message."),
    value: str = typer.Argument("", help="The code, the answer, or nothing for a solved CAPTCHA."),
    by: str = typer.Option("whatsapp", "--by"),
) -> None:
    """Answer a question the person's Claude asked (the ref from the WhatsApp message)."""
    bootstrap()
    from jobwright.apply.hitl import ProvideError, provide

    try:
        row = provide(pending_id, value, by=by)
    except ProvideError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    what = {"email_code": "Code passed on", "captcha": "Marked solved", "answer": "Answer saved"}[row["kind"]]
    console.print(f"[green]{what}[/green] ({row['company']}).")


@apply_app.command("pending")
def apply_pending(all_: bool = typer.Option(False, "--all", help="Include resolved / expired.")) -> None:
    """Open questions waiting for the person."""
    bootstrap()
    from jobwright.apply.hitl import list_pending

    rows = list_pending(None if all_ else "open")
    if not rows:
        console.print("[dim]No open requests.[/dim]")
    for r in rows:
        console.print(f"{r['id']}  {r['kind']:<10} {r['status']:<9} {r['company'] or '':<24} {r['prompt'][:80]}")


@apply_app.command("submissions")
def apply_submissions(limit: int = typer.Option(10, "--limit"), as_json: bool = typer.Option(False, "--json")) -> None:
    """Recent apply attempts with their evidence."""
    bootstrap()
    from jobwright.apply.evidence import list_submissions

    rows = list_submissions(limit)
    if as_json:
        console.print_json(json.dumps(rows, default=str))
        return
    for r in rows:
        console.print(f"#{r['id']} {r['started_at'][:16]} {'dry ' if r['dry_run'] else 'LIVE'} "
                      f"{r['outcome']:<14} {r['title']} @ {r['company']}  "
                      f"{r.get('verification_confidence') or ''}  ${r.get('cost_usd') or 0:.3f}")


@apply_app.command("resume")
def apply_resume() -> None:
    """Clear an auto-pause (after checking why the last attempts failed)."""
    bootstrap()
    from jobwright.users import update_user

    active = _active()
    if not active:
        console.print("[red]Use --user.[/red]")
        raise typer.Exit(code=1)
    update_user(active, apply_paused=False, apply_paused_reason="")
    console.print(f"[green]Auto-apply resumed[/green] for {active}.")


# ---------------------------------------------------------------------------
# answers
# ---------------------------------------------------------------------------


@answers_app.command("show")
def answers_show(as_json: bool = typer.Option(False, "--json")) -> None:
    """Every saved answer with its source and date."""
    bootstrap()
    from jobwright.apply.answers import SPECS, load_answers

    bank = load_answers()
    if as_json:
        console.print_json(json.dumps(bank.as_public_dict()))
        return
    for spec in SPECS:
        entry = bank.entry(spec.key)
        tag = "[magenta]attest[/magenta]" if spec.attestation else "field "
        if entry:
            console.print(f"{tag} {spec.key:<30} {entry['value']}  [dim]({entry['source']}, {entry['updated_at']})[/dim]")
        else:
            console.print(f"{tag} {spec.key:<30} [dim]-[/dim]")
    for entry in bank.data["custom"].values():
        console.print(f"custom {entry['question'][:60]:<30} {entry['value']}  [dim]({entry['source']})[/dim]")


@answers_app.command("set")
def answers_set(
    key: str = typer.Argument(..., help="Answer key (see `answers show`)."),
    value: str = typer.Argument(..., help="The answer, exactly as it should be given ('' clears it)."),
) -> None:
    """Save one answer."""
    bootstrap()
    from jobwright.apply.answers import set_answers

    try:
        set_answers({key: value}, source="cli")
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1)
    console.print(f"[green]Saved[/green] {key}.")


@answers_app.command("missing")
def answers_missing() -> None:
    """Answers still needed before automatic applications can run smoothly."""
    bootstrap()
    from jobwright.apply.answers import load_answers

    missing = load_answers().missing()
    if not missing:
        console.print("[green]All answers saved.[/green]")
        return
    for spec in missing:
        console.print(f"{'attestation' if spec.attestation else 'field':<12} {spec.key:<30} {spec.label}")


@answers_app.command("import-profile")
def answers_import_profile() -> None:
    """Copy phone / address / links from profile.json (never attestations)."""
    bootstrap()
    from jobwright.apply.answers import seed_from_profile

    seeded = seed_from_profile()
    console.print(f"[green]Copied[/green] {', '.join(seeded) or 'nothing new'}.")
