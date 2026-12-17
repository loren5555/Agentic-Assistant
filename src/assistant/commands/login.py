"""Interactive sign-in outside the service and its workflow logs."""

import asyncio
import sys


def run(options):
    """Keep raw exceptions from the browser and token exchange out of CLI output."""
    if options.target == "codex":
        from plugins._shared.chatgpt import ChatGPTAuthError, login

        try:
            asyncio.run(login())
        except KeyboardInterrupt:
            print("Sign-in cancelled.", file=sys.stderr)
            raise SystemExit(130) from None
        except ChatGPTAuthError as error:
            raise SystemExit(str(error)) from None
        except Exception:
            raise SystemExit("ChatGPT sign-in failed. Retry with python -m assistant login codex.") from None
        print("Using ChatGPT plan for eligible Assistant requests. Manage usage at https://chatgpt.com/settings/usage")
