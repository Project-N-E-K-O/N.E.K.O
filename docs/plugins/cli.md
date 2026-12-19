# Publish and update a plugin

Use this page to put a working plugin on the [N.E.K.O Plugin Market](https://market.project-neko.cn), and to release new versions later. To give the plugin to one person, you need none of this: in **Plugin forge**, click **Build package** on the project's **Overview** tab, or run `neko-plugin build`. Then send the `.neko-plugin` file.

There are two ways, and they do the same work:

- **The Publish tab.** Open **Plugin forge**, choose your project, then **Publish**. It works in the installed app and in a source checkout. It shows each step, what is missing, and the button to press.
- **The command line.** It needs a source checkout ([Quick start](./quick-start)). The examples use a plugin named `hello_world` and run from the N.E.K.O root.

| Step | Publish tab | Command line |
| --- | --- | --- |
| 0. Tools | **Prepare tools** | `git`, `uv`, and `gh` if you want |
| 1. Public repository | **Public repository** | `create-repo`, `git push` |
| 2. Checks | **Verification workflow** | `precheck`, then Verify on GitHub |
| 3. Review, first time only | **Market submission** | The Market website |
| 4. Version on GitHub | **GitHub Release** | `publish` |
| 5. Version on the Market | **Market version** | done by `publish` |

## Before you start

You need a GitHub account, a Market account with a verified email, [Git](https://git-scm.com/downloads) with your name and email set, and [uv](https://docs.astral.sh/uv/). The installed app prepares its own `uv`: click **Prepare plugin tools** once.

[GitHub CLI](https://cli.github.com/) (`gh`) is optional but helps. Sign in with `gh auth login`, or set the environment variable `GH_TOKEN`. Without either, GitHub allows only 60 reads per hour, and a longer `publish` can stop at that limit.

### Files that publishing needs

`neko-plugin init` and **New plugin** create all of them:

```text
hello_world/
├── .git/
├── .github/workflows/verify.yml
├── .github/workflows/release.yml
├── .gitignore
├── .vscode/settings.json
├── .vscode/tasks.json
├── README.md
├── __init__.py
├── plugin.toml
└── tests/test_smoke.py
```

If your plugin is older or lost some of them, run this. It keeps the files you have:

```bash
uv run neko-plugin setup-repo hello_world --git --github-actions
```

The plugin folder must be its own Git repository. A plugin that is only tracked by the N.E.K.O repository cannot be published.

### ID and version

- The ID is permanent. Users' data and the Market entry belong to it. It must match `^[a-z][a-z0-9_]*$` and have at most 100 characters.
- The version starts with `X.Y.Z`, is a valid [PEP 440](https://peps.python.org/pep-0440/) version, and has at most 50 characters.
- Each version number can be used once. This also holds after you withdraw it, and across stable and beta.

### Limits

| What | Limit |
| --- | --- |
| One file | 2 MiB. Common image, audio, video, font and model files are exempt. |
| The package | 32 MiB |
| The package, unpacked | 128 MiB |
| Files and folders together | 5000 |
| Programs, compiled libraries, archives, wheels | none |

The Market does not enforce these limits at the moment, and `precheck` does not check them. Stay within them anyway, because they can come back. To check the package against them, set the environment variable `NEKO_PLUGIN_MARKET_SECURITY_CHECKS` to `1` and run `precheck`.

## 1. Put the plugin in a public repository

**Publish tab:** on **Public repository**, click **Create GitHub repository**. Without `gh`, the page shows the steps to do by hand. Then commit and push with the commands shown on that page.

**Command line:**

```bash
uv run neko-plugin create-repo hello_world
```

This creates the public repository `n.e.k.o_plugin_hello_world` under your account and sets it as `origin`. It does not push. Commit and push yourself:

```bash
cd plugin/plugins/hello_world
git add -A
git commit -m "Initial commit"
git push -u origin main
cd ../../..
```

Without `gh`, create an empty public repository on GitHub, without a README. Then run `git remote add origin <its URL>` in the plugin folder before you push. The repository name is a convention. The Market accepts any name.

::: warning Commit in the plugin folder
Run Git inside `plugin/plugins/hello_world/`. Do not push the N.E.K.O repository as your plugin.
:::

## 2. Pass the checks

After each push, GitHub runs the workflow **Verify N.E.K.O Plugin**. Run the same checks on your computer first.

**Publish tab:** on **Verification workflow**, click **Run check**.

**Command line:**

```bash
uv run neko-plugin precheck hello_world
```

Plain `check` is not enough. It does not run lint, tests or the build. See [Check levels](./cli-reference#check-levels).

Then push, open the **Actions** page of your repository, and wait until the workflow is green.

## 3. Submit the plugin for review

You do this once per plugin. A reviewer reads your repository. No package is sent at this point.

**Publish tab:** on **Market submission**, sign in, and choose a zone and one to five tags. Then click **Create a draft**, then **Submit for review**.

**Command line:** there is no command. Open the [submission page](https://market.project-neko.cn/#/upload), sign in, and enter your repository URL.

The Market reviews one exact commit: the one you submitted. While you wait, change nothing in the plugin and do not raise the version. If the first version is built from another commit, it goes to review again.

| State | What to do |
| --- | --- |
| Submitted, In review | Wait |
| Needs your action | Read the comments, fix the code, commit, run `precheck` and push. Then click **Send a new revision**, write what changed, and click **Send revision**. On the website, enter the new commit (`git rev-parse HEAD`) in your submission. |
| Approved | Publish the first version |
| Rejected, Withdrawn, Superseded, Closed | Fix the code, push, and create a new submission for the same repository |

A revision replaces the commit under review. It is not a new version of the plugin.

After the approval, the Market shows the plugin, but nobody can install it yet. That needs step 4.

## 4. Publish the version

**Publish tab:** on **GitHub Release**, click **Publish to GitHub + Market**.

**Command line:**

```bash
uv run neko-plugin publish hello_world
```

The command does this and stops at the first problem:

1. It checks that all changes are committed, that `release.yml` is current, and that `origin` is one GitHub repository.
2. It syncs the packages and runs the release check with your tests and a package build.
3. It checks that the commit is pushed, runs `lint`, and checks that the repository is public.
4. It pushes the tag `v<version>`, with the version from `plugin.toml`.
5. It waits until GitHub has built the Release with its three files: `hello_world.neko-plugin`, `hello_world.market-release-check.txt` and `market-evidence.json`.
6. It asks the Market to publish the Release as a stable version.

It never pushes your code, only the tag. It waits up to 15 minutes for GitHub (`--timeout`) and 30 minutes for the Market (`--market-wait`). Both options take seconds.

At the end it prints the answer of the Market. Users can install the version when the answer is `published` or `already_published`:

| `[MARKET] status=` | Meaning | What to do |
| --- | --- | --- |
| `published`, `already_published` | The version is live | Nothing |
| `accepted`, `waiting_build`, `verifying`, `retry_wait` | The Market is still working on it | Look at the version list on the Market later |
| `pending_review` | A reviewer must look at it, usually because it was not built from the approved commit | Wait |
| `approved` | A reviewer already approved this release | Check that it is in the version list on the Market |
| `rejected` | The Market refused this exact release | Fix it and publish a new version |
| `superseded` | A newer release of the same version replaced it | Look at the version list on the Market |
| `platform_attention` | The Market team must act | Contact the N.E.K.O team |

The last three make the command fail. The others end with exit code `0`.

## 5. Publish an update

An update needs no new submission.

1. Change the code.
2. Raise `version` in `plugin.toml`, or on the **Overview** tab of the project. It must be higher than the current stable version.
3. Commit, then run `precheck`. For a plugin outside `plugin/plugins/` it stops at files that are not committed. If it finds a problem, fix it and commit again.
4. Push, then publish as in step 4.

```bash
git -C plugin/plugins/hello_world add -A
git -C plugin/plugins/hello_world commit -m "Improve the greeting"

uv run neko-plugin precheck hello_world

git -C plugin/plugins/hello_world push
uv run neko-plugin publish hello_world
```

## Beta versions and release notes

`publish` always publishes to the stable channel and adds no release notes. For a beta, or to write notes, create only the GitHub Release:

```bash
uv run neko-plugin publish github hello_world
```

On the Publish tab, this is **GitHub Release only**. Then sign in to the Market, open the version page of your plugin, choose the Release, pick stable or beta, and add your notes.

A beta cannot become stable under the same number. Raise the version and publish a new Release.

## When publishing stops

Read the last `[FAIL]` line. After the fix, run the same command again. It repeats the checks, and then goes on with the tag or the Release that already exists.

| Message | What to do |
| --- | --- |
| `does not have its own git repository` | Run `setup-repo` with `--git`, as shown in [Files that publishing needs](#files-that-publishing-needs) |
| `uncommitted changes` | Commit the files, or add them to `.gitignore` |
| `git remote 'origin' must ...` | Connect one GitHub repository, as in [step 1](#_1-put-the-plugin-in-a-public-repository) |
| `dependency sync did not pass`, `release checks did not pass` | The reason is in the lines above. `precheck` shows it too. |
| `standard release workflow is not current` | See [Update the workflows](#update-the-workflows) |
| `has no upstream`, `HEAD is not pushed` | Run the `git push` command it prints |
| `is private`, `is not visible` | Make the repository public on GitHub |
| `Ruff check failed` | Run `uv run neko-plugin lint hello_world` and fix the lines it names |
| `remote tag v0.1.0 points to ..., not HEAD` | This version already exists with other code. Raise the version. |
| `local tag v0.1.0 points to ..., not HEAD` | Raise the version, or delete the tag with the command it prints |
| `release workflow for v0.1.0 concluded failure` | Open the link. If it was a network problem, run the workflow again on GitHub, then `publish` again. If the code must change, raise the version. |
| `GitHub API rate limit reached` | Run `gh auth login`, or set `GH_TOKEN` |
| `timed out waiting for ...` | Look at the **Actions** page, then run `publish` again |
| `still not accepted after ... s` | Notify the Market again later, as shown below |
| `release_version_not_newer` | Raise the version. If a Market link is printed, open it while signed in and publish the Release there once. |

To repeat only the last step, give the URL of the Release. On the Publish tab, this is **Notify Market**:

```bash
uv run neko-plugin publish market https://github.com/your-name/n.e.k.o_plugin_hello_world/releases/tag/v0.1.0
```

The Market refuses it if the plugin is not approved yet, or if you submitted the plugin with another repository.

### Update the workflows

**Publish tab:** on **Public repository**, click **Preview workflow updates**, then **Apply workflow updates**.

**Command line:**

```bash
uv run neko-plugin setup-repo hello_world --upgrade-github-actions --dry-run
uv run neko-plugin setup-repo hello_world --upgrade-github-actions
```

Then commit and push. This changes only `verify.yml`, `release.yml` and `ruff.toml`. If you edited one of them, the command prints `[CONFLICT]` with its name and changes nothing. In that case, move your own steps to another workflow file, delete the named file, and run the command again.

## Withdraw a version

Open the version page of your plugin on the Market, give a reason, and withdraw the version. You cannot undo this or use the number again. Fix the plugin and publish a higher version.

## Plugin in a subfolder of its repository

`publish` needs `.git` directly in the plugin folder, so it does not work for a plugin in a subfolder. Do it like this:

Put `.github/workflows/verify.yml` and `release.yml` at the top of the repository. Name the plugin folder in both files, below `plugin-id`:

```yaml
    with:
      plugin-id: hello_world
      plugin-directory: plugins/hello_world
```

Then push the tag yourself, for example `git tag v0.1.0` and `git push origin v0.1.0`. When the Release is ready, run `publish market` with its URL.

`.github`, `.vscode` and `.gitignore` can be at the top of the repository. GitHub finds them there. A local `precheck` still reports them as missing in the plugin folder.

A second optional input, `package-name`, gives the package another file name. Write it right below `plugin-id` and `plugin-directory` as a plain value, without quotes, a comment or a `${{ }}` expression. It also works for a plugin in its own repository: `publish` reads the name from `release.yml`.
