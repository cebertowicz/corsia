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


def _certificate_options(repo, args, env):
    """``git_settings`` for a fetch as Git options, and the rule that lets Git read the list.

    Options, because Safehouse passes on only the environment names it is given.
    """
    settings = git_settings(repo, args[-1], env)
    if not settings:
        return [], ''
    listed = Path(settings['GIT_SSL_CAINFO']).resolve(strict=False)
    return (['-c', f'http.sslCAInfo={listed}', '-c', f'http.sslCAPath={settings["GIT_SSL_CAPATH"]}'],
            f'\n(allow file-read* (literal "{sandbox_literal(listed)}"))\n')


def envelope(repo, args, *, policy, operation, policies, agent_account, env,
             thread_id, build_profile, build_argv):
    if sys.platform == 'linux':
        from tools.linux_shell import shell_argv
        command = shlex.join(git_argv(*args))
        return None, shell_argv(command, repo, thread_id=thread_id, policies=policies,
                                env=env, agent_account=agent_account,
                                controlled_policy=policy, controlled_operation=operation)
    options, list_rule = _certificate_options(repo, args, env) if operation == 'fetch' else ([], '')
    descriptor, raw_path = private_mkstemp(SHELL_ENVELOPE_DIR, prefix='corsia-controlled-git-', suffix='.sb')
    profile_path = Path(raw_path).resolve(strict=False)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(build_profile('', repo, profile_path, leased=False,
                controlled_policy=policy, controlled_operation=operation,
                policies=policies, agent_account=agent_account) + list_rule)
        argv = build_argv('', repo, profile_path, agent_account=agent_account)
        return profile_path, [*argv[:argv.index('--')], '--', *git_argv(*options, *args)]
    except BaseException:
        profile_path.unlink(missing_ok=True)
        raise
