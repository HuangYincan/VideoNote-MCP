"""Dispatch installation before importing the CLI's database/runtime setup."""
import sys


def main() -> None:
    # Windows consoles use Unicode, but redirected streams can default to a
    # legacy code page. Keep Chinese CLI output and MCP stdio UTF-8 there too.
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure is not None:
                reconfigure(encoding="utf-8", errors="backslashreplace")
    if len(sys.argv) > 1 and sys.argv[1] in ("-V", "--version"):
        from videonote_mcp import __version__

        print(f"VideoNote-MCP v{__version__}")
        return
    if len(sys.argv) > 1 and sys.argv[1] == "install":
        from videonote_mcp.installer import main as install

        raise SystemExit(install(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "config":
        # Setting a preference must not create/migrate the database or seed providers.
        from videonote_mcp.config import setup_environment

        setup_environment()
        from videonote_mcp.preferences_cli import config_cli

        config_cli(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] == "_install-runtime":
        from videonote_mcp.installer_runtime import main as runtime

        raise SystemExit(runtime(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help"):
        print("VideoNote: install | setup | config | transcriber | wemm | login | providers | proxy | cookie | export")
        print("Use -V or --version to show the CLI version.")
        print("Run without arguments to serve MCP over stdio.")
        return
    from videonote_mcp.cli import main as cli

    cli()


if __name__ == "__main__":
    main()
