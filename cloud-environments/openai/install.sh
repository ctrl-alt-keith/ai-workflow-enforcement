#!/usr/bin/env bash
set -euo pipefail
if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo "OpenAI cloud setup requires Linux x86_64" >&2
  exit 1
fi
TOOLS=/workspace/.onboarding-tools
ENFORCEMENT=/workspace/ai-workflow-enforcement
executor_path=$PATH
branch_options=()
branch_inputs=
linode_requirements="$ENFORCEMENT/cloud-environments/openai/linode-cli-requirements.txt"
if [[ $# -ne 0 ]]; then
  if [[ $# -ne 4 || $1 != --build-branch || $3 != --reviewed-branch-tip ]]; then
    echo "Use no arguments for main, or --build-branch NAME --reviewed-branch-tip COMMIT" >&2
    exit 1
  fi
  branch_options=("$@")
fi
if [[ -e "$TOOLS/task-start.ready" || -L "$TOOLS/task-start.ready" ]]; then
  echo "Cloud Setup requires a workspace without a task-start receipt" >&2
  exit 1
fi
build_record="$TOOLS/cloud-build.json"
if [[ -L "$build_record" || ( -e "$build_record" && ! -f "$build_record" ) ]]; then
  echo "Refusing to replace an unrelated Cloud build record" >&2
  exit 1
fi
check_build_sources() {
  PYTHONPATH="$ENFORCEMENT" /usr/bin/python3 -P -B -m enforcement.cloud_setup_source \
    --selection-mode main --catalog "$TOOLS/repositories.json" --workspace-root /workspace "${branch_options[@]}"
}
build_sources=$(check_build_sources) || { printf '%s\n' "$build_sources" >&2; exit 1; }
printf '%s\n' "$build_sources"
if [[ ${#branch_options[@]} -ne 0 ]]; then
  branch_commit=$4
  if [[ ! -f ${BASH_SOURCE[0]:-} ]] ||
      ! git --no-replace-objects -C "$ENFORCEMENT" show "$branch_commit:cloud-environments/openai/install.sh" |
      cmp -s -- "${BASH_SOURCE[0]}" -; then
    echo "Executing installer differs from the reviewed hosted branch" >&2
    exit 1
  fi
  branch_inputs=$(mktemp -d)
  trap 'rm -f -- "$branch_inputs/op_runtime.py" "$branch_inputs/cloud_task_start.py" "$branch_inputs/linode-cli-requirements.txt"; rmdir -- "$branch_inputs"' EXIT
  for input in op_runtime.py cloud_task_start.py; do
    git --no-replace-objects -C "$ENFORCEMENT" show "$branch_commit:enforcement/$input" > "$branch_inputs/$input"
  done
  git --no-replace-objects -C "$ENFORCEMENT" show "$branch_commit:cloud-environments/openai/linode-cli-requirements.txt" > "$branch_inputs/linode-cli-requirements.txt"
  linode_requirements="$branch_inputs/linode-cli-requirements.txt"
fi
rm -f -- "$build_record"
export PIP_CACHE_DIR=/tmp/onboarding-pip-cache
export UV_CACHE_DIR=/tmp/onboarding-uv-cache
export npm_config_cache=/tmp/onboarding-npm-cache
export GOCACHE=/tmp/onboarding-go-cache
export GOPATH="$TOOLS/gopath"
export PATH="$TOOLS/bin:$TOOLS/go/bin:$TOOLS/node_modules/.bin:$PATH"
mkdir -p "$TOOLS"/{bin,downloads,apt/lists/partial,apt/archives/partial,apt/sourceparts,sysroot}

# A task already has isolated checkouts. Do not create worktrees or alter source.
cat > "$TOOLS/activate.sh" <<'EOF'
export PATH="/workspace/.onboarding-tools/bin:/workspace/.onboarding-tools/go/bin:/workspace/.onboarding-tools/node_modules/.bin:$PATH"
export PIP_CACHE_DIR=/tmp/onboarding-pip-cache
export UV_CACHE_DIR=/tmp/onboarding-uv-cache
export npm_config_cache=/tmp/onboarding-npm-cache
export GOCACHE=/tmp/onboarding-go-cache
export GOPATH=/workspace/.onboarding-tools/gopath
EOF

# Stage CPython through the platform's uv, using only its versioned entrypoint.
python_version=3.13.16
UV_PYTHON_BIN_DIR="$TOOLS/bin" uv --system-certs --no-config --no-cache python install \
  --install-dir "$TOOLS/python" "cpython@$python_version"
for default_python in "$TOOLS/bin/python" "$TOOLS/bin/python3"; do
  if [[ -L "$default_python" && "$(realpath -- "$default_python")" == "$TOOLS/python/"* ]]; then
    echo "Cloud Setup would override the platform default ${default_python##*/}" >&2
    exit 1
  fi
done
managed_python="$TOOLS/bin/python3.13"
if [[ ! -x "$managed_python" || "$(realpath -- "$managed_python")" != "$TOOLS/python/"* ]]; then
  echo "Cloud Setup did not install the managed python3.13 entrypoint" >&2
  exit 1
fi
(
  probe=$(mktemp -d "$TOOLS/.python-probe.XXXXXXXX")
  trap 'rm -rf -- "$probe"' EXIT
  export PIP_CONFIG_FILE=/dev/null PIP_NO_INDEX=1
  "$managed_python" -I -m venv "$probe/venv"
  "$probe/venv/bin/python" -I -c 'import platform, sys; sys.exit(0 if platform.python_version() == sys.argv[1] else "Unexpected managed Python version")' "$python_version"
  "$probe/venv/bin/python" -I -m pip --version
  "$probe/venv/bin/pip" --version
)

# Linode CLI: hash-locked PyPI packages in a venv using the managed Python.
linode_venv="$TOOLS/linode-cli"
linode_link="$TOOLS/bin/linode-cli"
if [[ -L "$linode_link" ]]; then
  if [[ $(readlink -- "$linode_link") != ../linode-cli/bin/linode-cli ]]; then
    echo "Refusing to replace an unrelated linode-cli entrypoint" >&2
    exit 1
  fi
elif [[ -e "$linode_link" ]]; then
  echo "Refusing to replace an unrelated linode-cli entrypoint" >&2
  exit 1
fi
if [[ -L "$linode_venv" || ( -e "$linode_venv" && ! -f "$linode_venv/pyvenv.cfg" ) ]]; then
  echo "Refusing to replace an unrelated linode-cli environment" >&2
  exit 1
fi
if [[ -d "$linode_venv" ]]; then
  "$managed_python" -I -m venv --upgrade "$linode_venv"
else
  "$managed_python" -I -m venv "$linode_venv"
fi
uv --system-certs --no-config pip sync --python "$linode_venv/bin/python" --default-index https://pypi.org/simple --require-hashes --no-build "$linode_requirements"
if [[ ! -L "$linode_link" ]]; then
  ln -s ../linode-cli/bin/linode-cli "$linode_link"
fi
"$linode_link" --skip-config --version
"$linode_link" --skip-config --help >/dev/null

# Shared npm CLI inventory: use package@version for pins or @latest for stable updates.
# Keep tools outside repository manifests and lockfiles.
NPM_CLI_PACKAGES=(
  markdownlint-cli2@0.23.2
  @anthropic-ai/claude-code@latest
)
npm_config_proxy="${HTTPS_PROXY:-}" npm_config_https_proxy="${HTTPS_PROXY:-}" npm install --prefix "$TOOLS" --ignore-scripts "${NPM_CLI_PACKAGES[@]}"
# Claude's postinstall links its platform-specific binary; no authentication.
npm_config_proxy="${HTTPS_PROXY:-}" npm_config_https_proxy="${HTTPS_PROXY:-}" npm rebuild --prefix "$TOOLS" @anthropic-ai/claude-code
claude --version

# GitHub CLI: latest stable official release, verified against its SHA-256 manifest.
gh_tag=$(curl -fLsS https://api.github.com/repos/cli/cli/releases/latest | python3 -c 'import json, re, sys; r=json.load(sys.stdin); t=r["tag_name"]; assert not r["draft"] and not r["prerelease"] and re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", t); print(t)')
gh_version=${gh_tag#v}
dpkg --compare-versions "$gh_version" ge 2.82.1
gh_arch=amd64
gh_archive="gh_${gh_version}_linux_${gh_arch}.tar.gz"
gh_base="https://github.com/cli/cli/releases/download/$gh_tag"
curl -fLsS "$gh_base/$gh_archive" -o "$TOOLS/downloads/$gh_archive"
curl -fLsS "$gh_base/gh_${gh_version}_checksums.txt" -o "$TOOLS/downloads/gh_checksums.txt"
(cd "$TOOLS/downloads" && python3 - "$gh_archive" <<'GH_CHECKSUM'
import pathlib, re, sys
name = sys.argv[1]
matches = [line for line in pathlib.Path('gh_checksums.txt').read_text().splitlines()
           if line.split() and line.split()[-1] == name]
if len(matches) != 1 or not re.fullmatch(r'[0-9a-fA-F]{64}\s+\*?' + re.escape(name), matches[0]):
    raise SystemExit('Missing or ambiguous GitHub CLI checksum')
pathlib.Path('gh_selected.sha256').write_text(matches[0] + '\n')
GH_CHECKSUM
sha256sum -c gh_selected.sha256)
tar -xzf "$TOOLS/downloads/$gh_archive" -C "$TOOLS/downloads" "gh_${gh_version}_linux_${gh_arch}/bin/gh"
install -m 755 "$TOOLS/downloads/gh_${gh_version}_linux_${gh_arch}/bin/gh" "$TOOLS/bin/gh"
"$TOOLS/bin/gh" --version

if ! test -x "$TOOLS/go/bin/go"; then
  curl -fLsS https://dl.google.com/go/go1.27.3.linux-amd64.tar.gz -o "$TOOLS/downloads/go1.27.3.linux-amd64.tar.gz"
  echo "65efbc80fdc1fa2cd2631cad5b481777a68e8725f34e89f50fc6ac714e379b40  $TOOLS/downloads/go1.27.3.linux-amd64.tar.gz" | sha256sum -c -
  tar -xzf "$TOOLS/downloads/go1.27.3.linux-amd64.tar.gz" -C "$TOOLS"
fi
if [[ $("$TOOLS/go/bin/go" version) != 'go version go1.27.3 linux/amd64' ]]; then
  echo "Managed Go version differs from pinned go1.27.3 linux/amd64" >&2
  exit 1
fi
if ! test -x "$TOOLS/bin/terraform"; then
  curl -fLsS https://releases.hashicorp.com/terraform/1.16.4/terraform_1.16.4_SHA256SUMS -o "$TOOLS/downloads/terraform_SHA256SUMS"
  curl -fLsS https://releases.hashicorp.com/terraform/1.16.4/terraform_1.16.4_linux_amd64.zip -o "$TOOLS/downloads/terraform_1.16.4_linux_amd64.zip"
  (cd "$TOOLS/downloads" && sha256sum -c --ignore-missing terraform_SHA256SUMS)
  unzip -o "$TOOLS/downloads/terraform_1.16.4_linux_amd64.zip" terraform -d "$TOOLS/bin"
fi
"$TOOLS/bin/terraform" version -json | python3 -c 'import json, sys; v=json.load(sys.stdin); sys.exit(0 if (v.get("terraform_version"), v.get("platform")) == ("1.16.4", "linux_amd64") else "Managed Terraform version differs from pinned 1.16.4 linux_amd64")'

# Verify the official AWS CLI v2 archive with AWS's pinned signing key.
if ! test -x "$TOOLS/bin/aws"; then
  curl -fLsS https://awscli.amazonaws.com/v2/install.sh -o "$TOOLS/downloads/aws-install.sh"
  python3 - "$TOOLS/downloads/aws-install.sh" "$TOOLS/downloads/aws-cli-signing-key.asc" <<'AWS_KEY'
from pathlib import Path
import re
import sys
source = Path(sys.argv[1]).read_text()
match = re.search(r"readonly AWS_CLI_PGP_KEY='(-----BEGIN PGP PUBLIC KEY BLOCK-----.*?-----END PGP PUBLIC KEY BLOCK-----)'", source, re.S)
if match is None:
    raise SystemExit("AWS signing key unavailable")
Path(sys.argv[2]).write_text(match.group(1) + "\n")
AWS_KEY
  mkdir -p "$TOOLS/aws-gnupg"
  chmod 700 "$TOOLS/aws-gnupg"
  gpg --homedir "$TOOLS/aws-gnupg" --batch --show-keys --with-colons "$TOOLS/downloads/aws-cli-signing-key.asc" |
    python3 -c 'import sys; f=[r.split(":")[9] for r in sys.stdin.read().splitlines() if r.startswith("fpr:")]; sys.exit(0 if f == ["FB5DB77FD5C118B80511ADA8A6310ACC4672475C"] else "Unexpected AWS CLI signing key")'
  gpg --homedir "$TOOLS/aws-gnupg" --batch --import "$TOOLS/downloads/aws-cli-signing-key.asc"
  curl -fLsS https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip -o "$TOOLS/downloads/awscliv2.zip"
  curl -fLsS https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip.sig -o "$TOOLS/downloads/awscliv2.zip.sig"
  gpg --homedir "$TOOLS/aws-gnupg" --batch --verify "$TOOLS/downloads/awscliv2.zip.sig" "$TOOLS/downloads/awscliv2.zip"
  rm -rf -- "$TOOLS/downloads/aws-cli-installer"
  unzip -q -o "$TOOLS/downloads/awscliv2.zip" -d "$TOOLS/downloads/aws-cli-installer"
  # An interrupted install can leave aws-cli/v2/current but no bin/aws.
  rm -rf -- "$TOOLS/aws-cli"
  "$TOOLS/downloads/aws-cli-installer/aws/install" -i "$TOOLS/aws-cli" -b "$TOOLS/bin"
fi
"$TOOLS/bin/aws" --version 2>&1 | python3 -c 'import re, sys; sys.exit(0 if re.match(r"^aws-cli/2\.[0-9]+\.[0-9]+ ", sys.stdin.read()) else "Managed AWS CLI must be version 2")'
if ! test -x "$TOOLS/bin/kubectl"; then
  curl -fLsS https://dl.k8s.io/release/v1.37.1/bin/linux/amd64/kubectl -o "$TOOLS/downloads/kubectl"
  curl -fLsS https://dl.k8s.io/release/v1.37.1/bin/linux/amd64/kubectl.sha256 -o "$TOOLS/downloads/kubectl.sha256"
  (cd "$TOOLS/downloads" && echo "$(cat kubectl.sha256)  kubectl" | sha256sum -c -)
  install -m 755 "$TOOLS/downloads/kubectl" "$TOOLS/bin/kubectl"
fi
"$TOOLS/bin/kubectl" version --client --output=json | python3 -c 'import json, sys; v=json.load(sys.stdin).get("clientVersion", {}); sys.exit(0 if (v.get("gitVersion"), v.get("platform")) == ("v1.37.1", "linux/amd64") else "Managed kubectl version differs from pinned v1.37.1 linux/amd64")'

# Use authenticated APT metadata, downloading and extracting without root.
cat > "$TOOLS/apt/sources.list" <<'EOF'
deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] https://deb.debian.org/debian trixie main
EOF
APT_ARGS=(-o "Dir::Etc::sourcelist=$TOOLS/apt/sources.list" -o "Dir::Etc::sourceparts=$TOOLS/apt/sourceparts" -o "Dir::State::lists=$TOOLS/apt/lists" -o "Dir::Cache::archives=$TOOLS/apt/archives" -o Debug::NoLocking=1)
apt-get "${APT_ARGS[@]}" update
rm -f "$TOOLS"/apt/archives/*.deb
apt-get "${APT_ARGS[@]}" --download-only -y install ruby ruby-minitest shellcheck
for package in "$TOOLS"/apt/archives/*.deb; do
  test -f "$package" || continue
  dpkg-deb -x "$package" "$TOOLS/sysroot"
done
ln -sf ../sysroot/usr/bin/shellcheck "$TOOLS/bin/shellcheck"
cat > "$TOOLS/bin/ruby" <<'EOF'
#!/bin/sh
TOOLS=/workspace/.onboarding-tools/sysroot
export RUBYLIB="$TOOLS/usr/share/rubygems-integration/all/gems/minitest-5.25.4/lib:$TOOLS/usr/lib/ruby/3.3.0:$TOOLS/usr/lib/x86_64-linux-gnu/ruby/3.3.0:$TOOLS/usr/lib/ruby/vendor_ruby/3.3.0:$TOOLS/usr/lib/ruby/vendor_ruby"
exec /lib64/ld-linux-x86-64.so.2 --library-path "$TOOLS/usr/lib/x86_64-linux-gnu:/usr/lib/x86_64-linux-gnu" "$TOOLS/usr/bin/ruby3.3" "$@"
EOF
chmod +x "$TOOLS/bin/ruby"
ruby -e 'require "yaml"; require "minitest/autorun"'
go version
terraform version
kubectl version --client
shellcheck --version

# 1Password CLI: refresh from stable APT using its fetched signing key.
# This step requires downloads.1password.com in the applied network policy.
curl -fLsS https://downloads.1password.com/linux/keys/1password.asc -o "$TOOLS/downloads/1password.asc"
mkdir -p "$TOOLS/gnupg"
chmod 700 "$TOOLS/gnupg"
gpg --homedir "$TOOLS/gnupg" --batch --yes --dearmor --output "$TOOLS/apt/1password.gpg" "$TOOLS/downloads/1password.asc"
printf 'deb [arch=amd64 signed-by=%s] https://downloads.1password.com/linux/debian/amd64 stable main\n' "$TOOLS/apt/1password.gpg" > "$TOOLS/apt/sourceparts/1password.list"
apt-get "${APT_ARGS[@]}" update
# Download the current candidate into a fresh directory so cached older packages
# cannot overwrite the latest stable binary during extraction.
op_download_dir=$(mktemp -d "$TOOLS/downloads/1password.XXXXXXXX")
(cd "$op_download_dir" && apt-get "${APT_ARGS[@]}" download 1password-cli)
for package in "$op_download_dir"/1password-cli_*.deb; do dpkg-deb -x "$package" "$TOOLS/sysroot"; done
rm -r "$op_download_dir"
current_sources=$(check_build_sources) || { printf '%s\n' "$current_sources" >&2; exit 1; }
if [[ "$current_sources" != "$build_sources" ]]; then
  echo "Cloud Setup build sources changed before CLI installation" >&2
  exit 1
fi
# Install the same CLI router used by the local entrypoint.
CAK_SETUP_BRANCH_INPUTS="$branch_inputs" python3 - <<'OP_WRAPPER_SETUP'
import os
from pathlib import Path
from shutil import copyfile
import subprocess
tools = Path('/workspace/.onboarding-tools')
source = Path('/workspace/ai-workflow-enforcement/enforcement/op_runtime.py')
if branch_inputs := os.environ.get('CAK_SETUP_BRANCH_INPUTS'):
    source = Path(branch_inputs) / source.name
startup_source = source.with_name('cloud_task_start.py')
startup_launcher = tools / 'cloud-task-start.py'
if startup_launcher.is_symlink() or (startup_launcher.exists() and not startup_launcher.is_file()):
    raise SystemExit('Refusing to replace an unrelated Cloud startup launcher')
probe = Path('/workspace/secrets-lifecycle/scripts/check_cloud_op_compat.py')
if not probe.is_file():
    raise SystemExit('Cloud op startup requires the compatible secrets-lifecycle checkout')
if subprocess.run(['/usr/bin/python3', '-I', str(probe), str(source)],
                  env={'PATH': '/usr/bin:/bin'}, check=False).returncode:
    raise SystemExit('Cloud op startup stopped before changing the default entrypoint')
link = tools / 'bin/op'
if link.is_symlink():
    if str(link.readlink()) not in ('../sysroot/usr/bin/op', '../op-runtime.py'):
        raise SystemExit('Refusing to replace an unrelated op entrypoint')
elif link.exists():
    raise SystemExit('Refusing to replace an unrelated op entrypoint')
runtimes = (tools / 'op-runtime.py', tools / 'direct/bin/op')
if any(runtime.is_symlink() or (runtime.exists() and not runtime.is_file()) for runtime in runtimes):
    raise SystemExit('Refusing to replace an unrelated op runtime')
copyfile(startup_source, startup_launcher)
startup_launcher.chmod(0o755)
for runtime in runtimes:
    runtime.parent.mkdir(parents=True, exist_ok=True)
    copyfile(source, runtime)
    runtime.chmod(0o755)
if link.is_symlink():
    link.unlink()
link.symlink_to('../op-runtime.py')
OP_WRAPPER_SETUP
command -v op
op --version

# Expose managed tools through the existing inherited PATH, including non-login runners.
python3 - <<'TOOL_PATH_SETUP'
from pathlib import Path
directory = Path('/home/agent/.local/bin')
directory.mkdir(parents=True, exist_ok=True)
for name, target in {
    'op': '/workspace/.onboarding-tools/bin/op',
    'gh': '/workspace/.onboarding-tools/bin/gh',
    'claude': '/workspace/.onboarding-tools/node_modules/.bin/claude',
    'linode-cli': '/workspace/.onboarding-tools/bin/linode-cli',
}.items():
    link = directory / name
    if link.is_symlink() and str(link.readlink()) == target:
        continue
    if link.exists() or link.is_symlink():
        raise SystemExit(f'Refusing to overwrite an unrelated {link}')
    link.symlink_to(target)
TOOL_PATH_SETUP

# Configure the task executor's shell environment, not interactive shell dotfiles.
CAK_SETUP_EXECUTOR_PATH="$executor_path" python3 - <<'TASK_PATH_SETUP'
import errno
import json
import os
import shutil
import tomllib
from pathlib import Path

config = Path('/home/agent/.codex/config.toml')
tools = Path('/workspace/.onboarding-tools')
active_home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
if active_home.resolve() != config.parent.resolve():
    raise SystemExit('Cloud Setup cannot verify the active executor configuration location')
content = config.read_text() if config.exists() else ''
inherited = os.environ['CAK_SETUP_EXECUTOR_PATH']
directories = ['/home/agent/.local/bin', str(tools / 'bin'),
               str(tools / 'go/bin'), str(tools / 'node_modules/.bin')]
for entry in inherited.split(':'):
    if entry and not entry.startswith('/home/agent/.codex/tmp/') and entry not in directories:
        directories.append(entry)
value = ':'.join(directories)
expected = {
    'op': 'op-runtime.py', 'gh': 'bin/gh', 'aws': 'bin/aws',
    'kubectl': 'bin/kubectl', 'terraform': 'bin/terraform', 'go': 'go/bin/go',
    'claude': 'node_modules/.bin/claude', 'markdownlint-cli2': 'node_modules/.bin/markdownlint-cli2',
    'python3.13': 'bin/python3.13',
    'linode-cli': 'bin/linode-cli',
}
for name, target in expected.items():
    resolved = shutil.which(name, path=value)
    if resolved is None or Path(resolved).resolve() != (tools / target).resolve():
        raise SystemExit(f'Cloud Setup executor PATH does not resolve managed {name}')

# Accept a matching policy only with the PATH captured before this installer changed it.
configured = tomllib.loads(content).get('shell_environment_policy', {}).get('set', {}).get('PATH')
if configured == inherited == value:
    print('Cloud Setup verified the existing executor PATH policy')
    raise SystemExit(0)

begin = '# BEGIN managed cloud tool PATH\n'
end = '# END managed cloud tool PATH\n'
if begin in content:
    before, managed = content.split(begin, 1)
    _, after = managed.split(end, 1)
    content = before + after
policy = tomllib.loads(content).get('shell_environment_policy', {})
if 'PATH' in policy.get('set', {}):
    raise SystemExit('Refusing to replace an independently configured executor PATH')
# A dotted assignment at the document root preserves unrelated tables/settings.
addition = begin + 'shell_environment_policy.set.PATH = ' + json.dumps(value) + '\n' + end
updated = addition + content
tomllib.loads(updated)
try:
    config.write_text(updated)
except OSError as error:
    if error.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        raise SystemExit('Cloud Setup cannot write executor config without a verified existing PATH policy') from None
    raise
TASK_PATH_SETUP
build_record_tmp=$(mktemp "$TOOLS/.cloud-build.XXXXXXXX")
printf '%s\n' "$build_sources" > "$build_record_tmp"
mv -fT -- "$build_record_tmp" "$build_record"
