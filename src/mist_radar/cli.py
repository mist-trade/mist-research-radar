"""Pure CLI entrypoint for mist-research-radar."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated

import typer

from mist_radar.config import load_runtime_config
from mist_radar.pipeline import ResearchRadarPipeline, run_local_scheduler
from mist_radar.screener import OpenRouterScreener
from mist_radar.storage.gdrive import authenticate_gdrive

app = typer.Typer(
    name="mist-radar",
    help="Zero-residency quantitative research radar (MVP v1.0).",
    no_args_is_help=True,
)


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


@app.command("run-once")
def run_once(
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Run ingest/prefilter/screen without PDF, upload, or notify.",
        ),
    ] = False,
    env_file: Annotated[
        Path | None,
        typer.Option("--env-file", help="Optional path to .env file."),
    ] = None,
    config_dir: Annotated[
        Path | None,
        typer.Option("--config-dir", help="Override config directory."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Enable debug logs.")] = False,
) -> None:
    """Execute one full five-stage research radar run."""
    _setup_logging(verbose)
    runtime = load_runtime_config(env_file=env_file, config_dir=config_dir)
    pipeline = ResearchRadarPipeline(runtime)
    stats = pipeline.run_once(dry_run=dry_run)
    typer.echo(stats.model_dump_json(indent=2))


@app.command("schedule")
def schedule(
    cron: Annotated[
        str,
        typer.Option("--cron", help="5-field crontab expression (default: daily at 08:00)."),
    ] = "0 8 * * *",
    env_file: Annotated[
        Path | None,
        typer.Option("--env-file", help="Optional path to .env file."),
    ] = None,
    config_dir: Annotated[
        Path | None,
        typer.Option("--config-dir", help="Override config directory."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Enable debug logs.")] = False,
) -> None:
    """Run optional local in-process cron scheduler (for local debugging)."""
    _setup_logging(verbose)
    runtime = load_runtime_config(env_file=env_file, config_dir=config_dir)
    run_local_scheduler(runtime, cron_expr=cron)


@app.command("check-models")
def check_models(
    live: Annotated[
        bool,
        typer.Option("--live", help="Send a minimal live completion probe to each model."),
    ] = False,
    env_file: Annotated[
        Path | None,
        typer.Option("--env-file", help="Optional path to .env file."),
    ] = None,
    config_dir: Annotated[
        Path | None,
        typer.Option("--config-dir", help="Override config directory."),
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Enable debug logs.")] = False,
) -> None:
    """Check availability of OpenRouter fallback chain models."""
    _setup_logging(verbose)
    runtime = load_runtime_config(env_file=env_file, config_dir=config_dir)
    screener = OpenRouterScreener(
        runtime.settings,
        runtime.models,
        screening_prompt=runtime.screening_prompt,
        tombstones_text=runtime.tombstones_text,
    )
    results = screener.check_models(live=live)
    any_ok = False
    for item in results:
        status = "OK" if item.ok else "FAIL"
        any_ok = any_ok or item.ok
        typer.echo(
            f"[{status}] {item.model_id} ({item.vendor}) "
            f"- {item.latency_ms:.0f}ms - {item.detail}"
        )
    if not any_ok:
        raise typer.Exit(code=1)


@app.command("auth-gdrive")
def auth_gdrive(
    credentials: Annotated[
        Path | None,
        typer.Option("--credentials", help="Path to OAuth2 Desktop App credentials.json."),
    ] = None,
    token: Annotated[
        Path | None,
        typer.Option("--token", help="Destination path for token.json."),
    ] = None,
    env_file: Annotated[
        Path | None,
        typer.Option("--env-file", help="Optional path to .env file."),
    ] = None,
) -> None:
    """Run Google Drive OAuth2 Desktop App authorization and save refresh_token."""
    runtime = load_runtime_config(env_file=env_file)
    cred_path = credentials or runtime.settings.gdrive_credentials_file
    token_path = token or runtime.settings.gdrive_token_file
    saved = authenticate_gdrive(cred_path, token_path)
    typer.echo(f"Google Drive OAuth token saved to: {saved}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
