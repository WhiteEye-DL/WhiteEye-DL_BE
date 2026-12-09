#!/bin/sh
# 웹훅이 있는 수신자에만 Slack 전송을 켠다.
set -eu
umask 077

configure_slack() {
    if [ -z "$1" ]; then return; fi
    printf '%s' "$1" > "/tmp/slack-$2.url"
    cat <<EOF
    slack_configs:
      - api_url_file: /tmp/slack-$2.url
        send_resolved: true
        title: 'WhiteEye {{ .CommonLabels.alertname }}'
        text: '{{ range .Alerts }}{{ .Annotations.summary }}{{ "\n" }}{{ end }}'
EOF
}

while IFS= read -r line; do
    printf '%s\n' "$line"
    case "$line" in
        '  - name: compliance') configure_slack "${SLACK_WEBHOOK_URL:-}" compliance ;;
        '  - name: ops') configure_slack "${SLACK_OPS_WEBHOOK_URL:-}" ops ;;
    esac
done < /ops/alertmanager.yml > /tmp/whiteeye-alertmanager.yml

exec /bin/alertmanager --config.file=/tmp/whiteeye-alertmanager.yml --storage.path=/alertmanager "$@"
