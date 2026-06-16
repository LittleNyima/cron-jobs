# 本脚本需要加入 root 用户的 crontab 中，每天 4:00 am 运行一次
set -eo pipefail

# ============================================================
# 通用工具
# ============================================================

prefix() {
  local prefix=$1
  shift
  {
    "$@" 2> >(while IFS= read -r line; do echo "${prefix} ${line}" >&2; done)
  } | while IFS= read -r line; do
    echo "${prefix} ${line}"
  done
  return ${PIPESTATUS[0]}
}

timestamp() {
  prefix "[$(date '+%Y-%m-%d %H:%M:%S')]" "$@"
}

run_or_abort() {
  local cmd="$*"
  "$@"
  local ret=$?
  if [ ${ret} -eq 0 ]; then
    echo "success: ${cmd}"
  else
    echo "failed: ${cmd}"
    exit 1
  fi
}

wrap_cmd() {
  timestamp run_or_abort "$@"
}

# ============================================================
# 准备
# ============================================================

workdir=$(realpath $(dirname "$0"))
cd ${workdir}
echo "workdir: ${workdir}"
backup_dir="/tmp/scheduled-backup-$(date +%Y%m%d)-$(openssl rand -hex 4)"
mkdir -p ${backup_dir}
trap "rm -rf ${backup_dir}" EXIT
source .env
python_executable=$workdir/.venv/bin/python

# ============================================================
# postgresql 备份
# ============================================================

backup_postgresql() {
  local backup_dir=$1
  local db_name=$2
  local postgresql_backup_dir="${backup_dir}/postgresql/${db_name}"
  echo "backup_postgresql: ${db_name} -> ${postgresql_backup_dir}"
  mkdir -p ${postgresql_backup_dir}
  local pg_dump_cmd="sudo -u postgres pg_dump -Fd -Z 6 -f ${postgresql_backup_dir} ${db_name}"
  chown -R postgres:postgres ${postgresql_backup_dir}
  echo "${pg_dump_cmd}"
  eval ${pg_dump_cmd}
  chown -R root:root ${postgresql_backup_dir}
  prefix "archive ${db_name}:" tar -zcvf ${postgresql_backup_dir}.tar.gz -C ${backup_dir}/postgresql ${db_name}
  rm -rf ${postgresql_backup_dir}
  echo "backup_postgresql: archive -> ${postgresql_backup_dir}.tar.gz"
  echo "backup_postgresql: put ${postgresql_backup_dir}.tar.gz to s3"
  local backup_key="postgresql/${db_name}.tar.gz"
  ${python_executable} ${workdir}/s3_put_with_rotation.py ${postgresql_backup_dir}.tar.gz ${backup_key}
}

for db_name in ${POSTGRESQL_DATABASES}; do
  wrap_cmd backup_postgresql ${backup_dir} ${db_name}
done
