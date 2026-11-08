#!/bin/bash
# WeRSS + intel-pipeline 采集健康巡检（Mac 侧入口）
# 双击或在终端运行：scripts/werss-checkup.command
#
# 回答三个问题：
#   1. WeRSS 是否在跑、自动采集开关是否打开、cron 是什么
#   2. 最近各整点是否真的采了（按小时统计采集动作）
#   3. 管线侧最近有没有新内容进来
#
# 依赖：~/.ssh/config 里有主机别名 my-windows（ZeroTier 10.207.251.86）

set -u
WIN_HOST="${WIN_HOST:-my-windows}"
SSH_OPTS=(-o ConnectTimeout=15 -o BatchMode=yes)

hr() { printf '\n%s\n' "============================================================"; }

hr
echo "WeRSS 采集巡检  @ $(date '+%Y-%m-%d %H:%M:%S')"
hr

if ! ssh "${SSH_OPTS[@]}" "$WIN_HOST" "echo probe" >/dev/null 2>&1; then
  echo "!! 连不上 $WIN_HOST —— 检查 Windows 是否开机、ZeroTier 是否在线"
  echo "   (ZeroTier IP 应为 10.207.251.86)"
  exit 1
fi

echo
echo "【1】WeRSS 实例体检（Windows 10.207.251.86）"
echo "------------------------------------------------------------"
ssh "${SSH_OPTS[@]}" "$WIN_HOST" "cd /d %USERPROFILE% && run_checkup.bat" 2>&1

hr
echo "【2】管线侧最近产出（各源近 3 天入库量）"
echo "------------------------------------------------------------"
ssh "${SSH_OPTS[@]}" "$WIN_HOST" "cd /d %USERPROFILE% && run_qp.bat" 2>&1 | head -40

hr
echo "【3】RSS 出口连通性（16 个微信源，从 Mac 直连）"
echo "------------------------------------------------------------"
for fid in 3942502210 3547311802 3559713809 3571366695 3015041877 3524052466 \
           2391320846 3566830678 3871693692 3000076142 2396268083 3940700768 \
           3943710205 2398482581 2394889101 3097875156; do
  n=$(curl --noproxy '*' -s --max-time 20 "http://10.207.251.86:8001/rss/MP_WXS_$fid" | grep -o "<item>" | wc -l | tr -d ' ')
  code=$(curl --noproxy '*' -s -o /dev/null -w "%{http_code}" --max-time 20 "http://10.207.251.86:8001/rss/MP_WXS_$fid")
  if [ "$code" = "200" ] && [ "$n" -gt 0 ]; then
    printf "  OK   MP_WXS_%-12s items=%s\n" "$fid" "$n"
  else
    printf "  FAIL MP_WXS_%-12s HTTP=%s items=%s\n" "$fid" "$code" "$n"
  fi
done

hr
echo "巡检结束 @ $(date '+%H:%M:%S')"
echo
echo "判读要点："
echo "  · 定时采集开关必须为 ON，cron=[0 0 * * *] 即每小时整点"
echo "  · 【1】的「采集轮次」应能看到最近若干整点各有几十次采集动作"
echo "  · 若某整点缺失 → 服务当时不在跑，查计划任务 WeRSS-Verify 状态"
echo "  · 【1】号池覆盖检查若提示「不在号池」，该号不会被自动采集"
echo
