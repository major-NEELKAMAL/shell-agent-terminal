#!/usr/bin/env bash
# Runs install.sh as a normal user (with sudo) in fresh containers of each distro.
SRC=$(cd "$(dirname "$0")/.." && pwd)   # the shell-agent-terminal repo
OUT=${SCRATCH:-/tmp/shell-agent-tests}/docker-results
mkdir -p "$OUT"
docker volume create sa-pipcache >/dev/null

# What happens inside each container, as the normal user "tester":
read -r -d '' USER_STEPS <<'INNER'
cp -r /src /tmp/sa && cd /tmp/sa
echo "##### install.sh (answers: voice=y, recorder=y, model=n, go ahead=y)"
printf 'y\ny\nn\ny\n' | PIP_CACHE_DIR=/pipcache ./install.sh; echo "##### install exit code: $?"
echo "##### shell-agent --help"; ~/.local/bin/shell-agent --help | head -2
echo "##### shell-agent setup (answer n to mic test)"; printf 'n\n' | ~/.local/bin/shell-agent setup; echo "setup exit: $?"
echo "##### run a command through the agent's runner"
~/.local/share/shell-agent/venv/bin/python -c "from shellagent import runner; r = runner.run('echo hello from \$0; pwd', '/tmp'); print('exit', r.exit_code, '|', r.output, '| cwd', r.cwd)"
INNER

run() {  # run NAME IMAGE ROOT_PREP
  local name=$1 image=$2 prep=$3
  echo "===== $name ($image) started $(date +%T)"
  docker run --rm -v "$SRC":/src:ro -v sa-pipcache:/pipcache "$image" sh -c "
    $prep
    chmod 777 /pipcache
    $USER_ADD
    echo 'tester ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/tester
    cat > /tmp/steps.sh <<'X'
$USER_STEPS
X
    chmod 755 /tmp/steps.sh
    cd /tmp && sudo -u tester -H sh /tmp/steps.sh
  " > "$OUT/$name.log" 2>&1
  echo "===== $name finished $(date +%T), exit $?"
}

USER_ADD='useradd -m -s /bin/sh tester 2>/dev/null || adduser -D -s /bin/sh tester'
run ubuntu  ubuntu:24.04     'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 sudo >/dev/null'
run debian  debian:stable    'apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 sudo >/dev/null'
run fedora  fedora:latest    'dnf install -y -q python3 sudo >/dev/null; dnf install -y -q shadow-utils >/dev/null'
run arch    archlinux:latest 'pacman -Sy --noconfirm --quiet python sudo >/dev/null'
run alpine  alpine:latest    'apk add -q python3 sudo shadow'
run alpine-with-bash alpine:latest 'apk add -q python3 sudo shadow bash'
echo "ALL DONE $(date +%T)"
