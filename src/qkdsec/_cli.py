"""Top-level ``qkdsec`` command-line interface.

Requires the ``cli`` (or ``doctor``) extra: ``pip install qkdsec[cli]``.

Subcommands::

    qkdsec doctor <base_url> [--slave-sae-id SAE] [--cert PATH] [--key PATH]
        [--slave-kme-url URL] [--slave-cert PATH] [--slave-key PATH]
        [--ca-cert PATH] [--format text|json|html] [--output FILE]
        [--no-consume] [--samples N]

    qkdsec status <base_url> <slave_sae_id> [--cert ...] [--key ...] [--ca-cert ...]

    qkdsec keys get <base_url> <slave_sae_id>
        [--number N] [--size S] [--cert ...] [--key ...] [--ca-cert ...]

    qkdsec keys retrieve <base_url> <master_sae_id> <key_id>...
        [--cert ...] [--key ...] [--ca-cert ...]

    qkdsec mock serve [--host HOST] [--port PORT] [--backend BACKEND]
        [--error-rate RATE]

    qkdsec version
"""

import dataclasses
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Optional

try:
    import typer
    from rich.console import Console
except ImportError as e:
    raise ImportError(
        "qkdsec CLI requires extra dependencies. "
        "Install with: pip install qkdsec[cli]"
    ) from e

from . import __version__
from .client import ETSI014Client
from .client.errors import KMEError

app = typer.Typer(
    name="qkdsec",
    help="ETSI GS QKD 014 toolkit — KME probe, status, and key fetch.",
    no_args_is_help=True,
    add_completion=False,
)
keys_app = typer.Typer(
    help="Fetch keys from a KME (enc_keys / dec_keys).",
    no_args_is_help=True,
)
app.add_typer(keys_app, name="keys")

mock_app = typer.Typer(
    help="Mock ETSI GS QKD 014 KME server.",
    no_args_is_help=True,
)
app.add_typer(mock_app, name="mock")

console = Console()
err_console = Console(stderr=True)


class OutputFormat(str, Enum):
    text = "text"
    json = "json"
    html = "html"


def _print_keys(keys, as_json: bool) -> None:
    """Print fetched key material (shared by ``keys get`` / ``keys retrieve``).

    Key bytes are secrets; remind the user they are going to stdout.
    """
    err_console.print(
        "[dim]warning: key material is printed to stdout — avoid shell "
        "history/logs capturing it.[/]"
    )
    if as_json:
        print(json.dumps(
            [{"key_id": k.key_id, "key_hex": k.key.hex(), "size_bits": k.size_bits}
             for k in keys],
            indent=2,
        ))
    else:
        for k in keys:
            console.print(f"  [cyan]{k.key_id}[/]  {k.key.hex()}  ({k.size_bits}b)")


# ── Shared options ────────────────────────────────────────────────────────


def _build_client(
    base_url: str,
    cert: Optional[Path],
    key: Optional[Path],
    ca_cert: Optional[Path],
    insecure: bool,
    timeout: float,
) -> ETSI014Client:
    if insecure:
        verify: bool | str = False
    elif ca_cert is not None:
        verify = str(ca_cert)
    else:
        verify = True

    client_cert: str | tuple[str, str] | None
    if cert and key:
        client_cert = (str(cert), str(key))
    elif cert:
        client_cert = str(cert)
    else:
        client_cert = None

    return ETSI014Client(
        base_url,
        client_cert=client_cert,
        verify=verify,
        timeout=timeout,
    )


# ── doctor ────────────────────────────────────────────────────────────────


@app.command(help="Probe a KME for ETSI GS QKD 014 conformance.")
def doctor(
    base_url: str = typer.Argument(..., help="KME base URL (e.g., https://kme.example.com)."),
    slave_sae_id: str = typer.Option(
        "sae-bob", "--slave-sae-id", "-s",
        help="The slave SAE ID to probe against.",
    ),
    cert: Optional[Path] = typer.Option(
        None, "--cert", help="Client certificate (PEM)."),
    key: Optional[Path] = typer.Option(
        None, "--key", help="Client private key (PEM)."),
    slave_kme_url: Optional[str] = typer.Option(
        None, "--slave-kme-url",
        help=(
            "Base URL of the slave SAE's KME. Needed for the dec_keys "
            "round trip, which the slave SAE must make (ETSI 014 §5.4)."
        ),
    ),
    slave_cert: Optional[Path] = typer.Option(
        None, "--slave-cert", help="Slave SAE client certificate (PEM)."),
    slave_key: Optional[Path] = typer.Option(
        None, "--slave-key", help="Slave SAE client private key (PEM)."),
    ca_cert: Optional[Path] = typer.Option(
        None, "--ca-cert", help="Path to CA certificate for TLS verification."),
    insecure: bool = typer.Option(
        False, "--insecure", help="Disable TLS verification (NOT for production)."),
    fmt: OutputFormat = typer.Option(
        OutputFormat.text, "--format", "-f",
        help="Output format.",
    ),
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Write report to file instead of stdout."),
    no_consume: bool = typer.Option(
        False, "--no-consume",
        help="Skip probes that consume real keys.",
    ),
    samples: int = typer.Option(
        5, "--samples", help="Latency probe sample count."),
    timeout: float = typer.Option(
        30.0, "--timeout", help="Per-request HTTP timeout in seconds."),
) -> None:
    from .doctor import format_html, format_json, format_text, run_all

    client = _build_client(base_url, cert, key, ca_cert, insecure, timeout)
    slave_client = None
    if slave_kme_url:
        slave_client = _build_client(
            slave_kme_url, slave_cert, slave_key, ca_cert, insecure, timeout
        )
    try:
        report = run_all(
            client,
            slave_sae_id=slave_sae_id,
            slave_client=slave_client,
            consume_keys=not no_consume,
            latency_samples=samples,
        )
    finally:
        client.close()
        if slave_client is not None:
            slave_client.close()

    if fmt is OutputFormat.text:
        rendered = format_text(report)
    elif fmt is OutputFormat.json:
        rendered = format_json(report)
    else:
        rendered = format_html(report)

    if output:
        output.write_text(rendered)
        err_console.print(f"[dim]Report written to {output}[/]")
    else:
        # For text format we already have terminal control codes; print raw.
        # For json/html, write plainly via sys.stdout.
        if fmt is OutputFormat.text:
            sys.stdout.write(rendered)
            if not rendered.endswith("\n"):
                sys.stdout.write("\n")
        else:
            print(rendered)

    raise typer.Exit(0 if report.passed else 1)


# ── status ────────────────────────────────────────────────────────────────


@app.command(help="Fetch KME status for a slave SAE.")
def status(
    base_url: str = typer.Argument(...),
    slave_sae_id: str = typer.Argument(...),
    cert: Optional[Path] = typer.Option(None, "--cert"),
    key: Optional[Path] = typer.Option(None, "--key"),
    ca_cert: Optional[Path] = typer.Option(None, "--ca-cert"),
    insecure: bool = typer.Option(False, "--insecure"),
    timeout: float = typer.Option(30.0, "--timeout"),
    as_json: bool = typer.Option(False, "--json", help="Emit raw JSON."),
) -> None:
    client = _build_client(base_url, cert, key, ca_cert, insecure, timeout)
    try:
        s = client.status(slave_sae_id)
    except KMEError as e:
        err_console.print(f"[red]Error:[/] {e}")
        raise typer.Exit(1) from None
    finally:
        client.close()

    payload = dataclasses.asdict(s)
    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        for k, v in payload.items():
            console.print(f"  [bold]{k}[/]: {v}")


# ── keys get / retrieve ───────────────────────────────────────────────────


@keys_app.command("get", help="Master SAE: fetch fresh keys via enc_keys.")
def keys_get(
    base_url: str = typer.Argument(...),
    slave_sae_id: str = typer.Argument(...),
    number: int = typer.Option(1, "--number", "-n"),
    size: int = typer.Option(256, "--size"),
    method: str = typer.Option("GET", "--method"),
    cert: Optional[Path] = typer.Option(None, "--cert"),
    key: Optional[Path] = typer.Option(None, "--key"),
    ca_cert: Optional[Path] = typer.Option(None, "--ca-cert"),
    insecure: bool = typer.Option(False, "--insecure"),
    timeout: float = typer.Option(30.0, "--timeout"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    client = _build_client(base_url, cert, key, ca_cert, insecure, timeout)
    try:
        keys = client.get_enc_keys(
            slave_sae_id, number=number, size=size, method=method.upper()
        )
    except KMEError as e:
        err_console.print(f"[red]Error:[/] {e}")
        raise typer.Exit(1) from None
    finally:
        client.close()

    _print_keys(keys, as_json)


@keys_app.command("retrieve", help="Slave SAE: retrieve keys by key_ID via dec_keys.")
def keys_retrieve(
    base_url: str = typer.Argument(...),
    master_sae_id: str = typer.Argument(
        ..., help="The SAE ID of the master SAE that obtained the keys."),
    key_ids: list[str] = typer.Argument(..., help="One or more key_IDs."),
    cert: Optional[Path] = typer.Option(None, "--cert"),
    key: Optional[Path] = typer.Option(None, "--key"),
    ca_cert: Optional[Path] = typer.Option(None, "--ca-cert"),
    insecure: bool = typer.Option(False, "--insecure"),
    timeout: float = typer.Option(30.0, "--timeout"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    client = _build_client(base_url, cert, key, ca_cert, insecure, timeout)
    try:
        keys = client.get_dec_keys(master_sae_id, key_ids=key_ids)
    except KMEError as e:
        err_console.print(f"[red]Error:[/] {e}")
        raise typer.Exit(1) from None
    finally:
        client.close()

    _print_keys(keys, as_json)


# ── mock ──────────────────────────────────────────────────────────────────


@mock_app.command("serve", help="Start a mock ETSI GS QKD 014 KME server.")
def mock_serve(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Host to bind to."),
    port: int = typer.Option(
        5000, "--port", "-p", help="Port to listen on."),
    backend: str = typer.Option(
        "classical", "--backend",
        help="Key source backend: 'classical' (default) or 'qiskit'.",
    ),
    error_rate: float = typer.Option(
        0.01, "--error-rate", min=0.0, max=0.11,
        help="Simulated channel error rate (0.0-0.11).",
    ),
) -> None:
    try:
        from .mock._pool import KeyPool
        from .mock._server import create_app
    except ImportError:
        err_console.print(
            "[red]Mock server requires Flask.[/] "
            "Install with: [bold]pip install qkdsec[mock][/bold]"
        )
        raise typer.Exit(1) from None

    console.print(f"[bold]Mock KME[/] starting on [cyan]http://{host}:{port}[/]")
    console.print(f"  Backend    : {backend}")
    console.print(f"  Error rate : {error_rate}")
    console.print("  Key source : BB84Protocol")
    console.print()
    console.print("  Test with:")
    console.print(
        f"    qkdsec doctor http://{host}:{port} "
        f"--slave-sae-id sae-bob --slave-kme-url http://{host}:{port} "
        f"--insecure"
    )
    console.print()

    pool = KeyPool(backend=backend, error_rate=error_rate)
    flask_app = create_app(pool=pool)
    flask_app.run(host=host, port=port, debug=False)


# ── version ───────────────────────────────────────────────────────────────


@app.command(help="Print the qkdsec version.")
def version() -> None:
    print(__version__)


if __name__ == "__main__":
    app()
