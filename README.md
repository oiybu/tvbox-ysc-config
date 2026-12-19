# 自建源订阅仓库

只维护自己的源，不聚合第三方订阅。GitHub Actions 每天 02:00 / 14:00 UTC 自动探活并提交更新。

## 分类

- 小说源：独立维护
- 漫画源：独立维护
- 影视 / 动漫源：合并在 `output/video.json`

当前包含 12 条影视 / 动漫自建源：8 条云端探活（`auto`），4 条机房 IP 受限、云端固定沿用 `lastGood`（`local`）。

## 订阅地址

- jsDelivr：
  `https://cdn.jsdelivr.net/gh/oiybu/tvbox-ysc-config@main/output/video.json`
- GitHub Raw：
  `https://raw.githubusercontent.com/oiybu/tvbox-ysc-config/main/output/video.json`

## 目录

```
config/sites.json          源清单（auto / local 两组，唯一需要手动维护的文件）
scripts/build.py           探活 + 生成订阅；自动回写 lastGood
output/video.json          影视 / 动漫订阅（{"sites":[...]}）
output/status.json         本次探测状态与数量统计
.github/workflows/update.yml  GitHub Actions 定时更新
```

## 更新规则

- `auto` 组：依次尝试 `home` 与 `mirrors`，跟随跳转到最终域名，拼接搜索接口验证关键词；成功后回写 `lastGood`。
- `local` 组：云端 Actions 不探活，直接使用 `lastGood` 输出；本机运行时正常探活。
- 探活全失败时沿用 `lastGood` 并标记 `stale`，不会因为临时网络问题把源删掉。
- 新增源：往 `config/sites.json` 对应分组加一条，写清 `key`、`name`、`adapter`、`home`、`mirrors`、`probe` 后提交即可，Actions 会自动重新生成。