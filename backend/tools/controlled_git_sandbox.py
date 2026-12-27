"""Build a controlled Git envelope without a Linux profile file."""
from __future__ import annotations
import os
from pathlib import Path
import shlex
import sys
from infra.backend_git import git_argv
from infra.https_context import git_settings
from tools.private_runtime_files import SHELL_ENVELOPE_DIR, private_mkstemp
from tools.sandbox_git import sandbox_literal


def _certificate_settings(repo, args, env):
    """``git_settings`` for a fetch as the start of its command, and the rules that let Git read them.

    ``env`` sets them inside the sandbox, because Safehouse passes on only the names it is given.
    """
    settings, rules = git_settings(repo, args[-1], env), ''
    for name, kind in (('GIT_SSL_CAINFO', 'literal'), ('GIT_SSL_CAPATH', 'subpath')):
        if settings.get(name):
            path = Path(repo, settings[name]).resolve(strict=False)
            settings[name] = str(path)
            rules += f'\n(allow file-read* ({kind} "{sandbox_literal(path)}"))\n'
    return ['/usr/bin/env', *map('='.join, settings.items())] if settings else [], rules


def envelope(repo, args, *, policy, operation, policies, agent_account, env,
             thread_id, build_profile, build_argv):
    if sys.platform == 'linux':
        from tools.linux_shell import shell_argv
        command = shlex.join(git_argv(*args))
        return None, shell_argv(command, repo, thread_id=thread_id, policies=policies,
                                env=env, agent_account=agent_account,
                                controlled_policy=policy, controlled_operation=operation)
    settings, list_rules = _certificate_settings(repo, args, env) if operation == 'fetch' else ([], '')
    descriptor, raw_path = private_mkstemp(SHELL_ENVELOPE_DIR, prefix='corsia-controlled-git-', suffix='.sb')
    profile_path = Path(raw_path).resolve(strict=False)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(build_profile('', repo, profile_path, leased=False,
                controlled_policy=policy, controlled_operation=operation,
                policies=policies, agent_account=agent_account) + list_rules)
        argv = build_argv('', repo, profile_path, agent_account=agent_account)
        return profile_path, [*argv[:argv.index('--')], '--', *settings, *git_argv(*args)]
    except BaseException:
        profile_path.unlink(missing_ok=True)
        raise
