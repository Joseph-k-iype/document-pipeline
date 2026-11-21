"""Start the workbench service with explicit .env configuration."""

import argparse


def main():
    import uvicorn

    from ..configuration import read_env
    from ..runtime.client import RuntimeSettings
    from .app import create_app

    parser = argparse.ArgumentParser(description="Knowledge Docs workbench API")
    parser.add_argument("--env", default=".env", help="Configuration file (default: .env)")
    args = parser.parse_args()
    env = read_env(args.env)
    uvicorn.run(
        create_app(RuntimeSettings.from_env(args.env)),
        host=env.get("KDOCS_API_HOST", "127.0.0.1"),
        port=int(env.get("KDOCS_API_PORT", "8000")),
    )


if __name__ == "__main__":
    main()
