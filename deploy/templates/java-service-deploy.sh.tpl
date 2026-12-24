#!/usr/bin/env bash
# ==============================================================================
# ObsHub 标准化 Java 业务服务发版/重启脚本模板（零断采、无悬空句柄）
# 版本：v0.4.6.6
#
# 解决历史高频事故：
#   1. 强制 cd 到部署目录，彻底杜绝相对路径日志逃逸到 /root/log/
#   2. 严禁同时使用 -Dlogging.file.name=X.log 与 > X.log 2>&1，避免 Logback
#      凌晨切割后 stdout 句柄死绑 (deleted) 临时文件导致磁盘泄漏
#   3. 严禁对运行中日志执行 `> app.log` 原地截断，避免产生 2GB+ \x00 稀疏空洞
#      或 Vector 偏移量卡死漏采
#   4. 统一采用「Logback RollingFileAppender 写业务日志」+「独立 bootstrap.err
#      兜底 JVM 早期启动异常」，配合 Vector checksum(lines=3) 实现零断采
# ==============================================================================
set -euo pipefail

APP_NAME="${APP_NAME:-easybiz-example-prod}"
DEPLOY_PATH="${DEPLOY_PATH:-/data/application/${APP_NAME}}"
JAR_FILE="${JAR_FILE:-${DEPLOY_PATH}/${APP_NAME}.jar}"
PID_FILE="${PID_FILE:-${DEPLOY_PATH}/${APP_NAME}.pid}"
JAVA_BIN="${JAVA_BIN:-/usr/java/jdk17/bin/java}"
PROFILE="${PROFILE:-prod}"
JVM_OPTS="${JVM_OPTS:--Dfile.encoding=UTF-8 -Xms512m -Xmx1024m -XX:+UseG1GC -XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=${DEPLOY_PATH}}"
# 可选：挂载 OpenTelemetry JavaAgent 实现 Log <-> Trace 关联
OTEL_AGENT_OPTS="${OTEL_AGENT_OPTS:-}"

LOG_DIR="${DEPLOY_PATH}/logs"
# 若业务已内置 Logback RollingFileAppender，则 LOG_MODE=logback（推荐）；
# 若业务仅打印到 stdout（无 FileAppender），则 LOG_MODE=stdout（自动 mv 轮转 + >> 追加）。
LOG_MODE="${LOG_MODE:-logback}"
APP_LOG="${DEPLOY_PATH}/${APP_NAME}.log"
BOOTSTRAP_ERR="${LOG_DIR}/bootstrap.err"

mkdir -p "${DEPLOY_PATH}" "${LOG_DIR}"
# 关键：必须先切换工作目录，防止 Logback 相对路径日志写到 /root/log/
cd "${DEPLOY_PATH}"

# 1. 优雅停机（先 SIGTERM 等待 20s，再 SIGKILL）
if [ -f "${PID_FILE}" ]; then
  OLD_PID="$(cat "${PID_FILE}" 2>/dev/null || true)"
  if [ -n "${OLD_PID}" ] && kill -0 "${OLD_PID}" 2>/dev/null; then
    echo "[deploy] stopping ${APP_NAME} (PID=${OLD_PID})..."
    kill -15 "${OLD_PID}" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "${OLD_PID}" 2>/dev/null || break
      sleep 1
    done
    if kill -0 "${OLD_PID}" 2>/dev/null; then
      echo "[deploy] force killing PID=${OLD_PID}"
      kill -9 "${OLD_PID}" 2>/dev/null || true
      sleep 1
    fi
  fi
fi

# 2. 按模式安全启动（杜绝 > 原地覆盖与双写冲突）
if [ "${LOG_MODE}" = "logback" ]; then
  # 推荐模式：由 Spring Boot / Logback 独立持有并滚动 ${APP_LOG}；
  # stdout 丢弃（避免与 FileAppender 重复落盘），仅保留 stderr 到独立 bootstrap.err 便于排查 JVM 启动失败。
  if [ -f "${BOOTSTRAP_ERR}" ] && [ "$(stat -c%s "${BOOTSTRAP_ERR}" 2>/dev/null || echo 0)" -gt 10485760 ]; then
    mv -f "${BOOTSTRAP_ERR}" "${BOOTSTRAP_ERR}.$(date +%Y%m%d_%H%M%S)"
    ls -1t "${LOG_DIR}"/bootstrap.err.* 2>/dev/null | tail -n +4 | xargs -r rm -f
  fi
  nohup "${JAVA_BIN}" ${OTEL_AGENT_OPTS} ${JVM_OPTS} \
    -Dspring.profiles.active="${PROFILE}" \
    -Dlogging.file.name="${APP_LOG}" \
    -Dlogging.logback.rollingpolicy.max-file-size=200MB \
    -Dlogging.logback.rollingpolicy.max-history=7 \
    -Dlogging.logback.rollingpolicy.total-size-cap=2GB \
    -jar "${JAR_FILE}" >/dev/null 2>>"${BOOTSTRAP_ERR}" &
else
  # 兼容模式（无 FileAppender）：先 mv 切旧文件（生成新 Inode + 新头 3 行），再用 >> 追加写入
  if [ -f "${APP_LOG}" ] && [ -s "${APP_LOG}" ]; then
    mv -f "${APP_LOG}" "${APP_LOG}.$(date +%Y%m%d_%H%M%S).bak"
    ls -1t "${DEPLOY_PATH}/${APP_NAME}.log."*.bak 2>/dev/null | tail -n +4 | xargs -r rm -f
  fi
  nohup "${JAVA_BIN}" ${OTEL_AGENT_OPTS} ${JVM_OPTS} \
    -Dspring.profiles.active="${PROFILE}" \
    -jar "${JAR_FILE}" >>"${APP_LOG}" 2>&1 &
fi

NEW_PID=$!
echo "${NEW_PID}" > "${PID_FILE}"
sleep 2
if ! kill -0 "${NEW_PID}" 2>/dev/null; then
  echo "[deploy] ERROR: ${APP_NAME} exited immediately! Check ${BOOTSTRAP_ERR} / ${APP_LOG}" >&2
  exit 1
fi
echo "[deploy] started ${APP_NAME} (PID=${NEW_PID}, mode=${LOG_MODE}, log=${APP_LOG})"
