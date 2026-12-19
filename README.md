# 自有源订阅仓库

只维护自己的源（自建 + 收编可用），不再聚合第三方订阅。GitHub Actions 每天 02:00 / 14:00 UTC 自动探活、域名自愈并提交更新。

## 免责声明

本仓库仅用于学习、研究与技术交流，所有源地址均来自互联网公开信息，不存储、制作或传播任何音视频内容，不提供下载或破解服务；相关内容版权归原网站及权利人所有。使用者应遵守当地法律法规，不得用于商业或违法用途，因使用本仓库产生的任何责任由使用者自行承担。如相关权利人认为内容侵犯权益，请通过仓库 Issues 联系，核实后将及时移除。

## 分类

- 小说源：`output/novel.json`
- 漫画源：`output/comic.json`
- 影视 / 动漫源：`output/video.json`

当前共 142 条：影视 / 动漫 110 条，小说 26 条，漫画 6 条。其中影视 / 动漫包含手写自建源与收编可用源，已按 id / 适配器 / 主域名合并去重。

## 订阅地址

- 影视 / 动漫（jsDelivr）：
  `https://cdn.jsdelivr.net/gh/oiybu/tvbox-ysc-config@main/output/video.json`
- 影视 / 动漫（GitHub Raw）：
  `https://raw.githubusercontent.com/oiybu/tvbox-ysc-config/main/output/video.json`
- 小说：
  `https://raw.githubusercontent.com/oiybu/tvbox-ysc-config/main/output/novel.json`
- 漫画：
  `https://raw.githubusercontent.com/oiybu/tvbox-ysc-config/main/output/comic.json`

## 目录

```
config/sites.json          手写源探活配置（auto 云端 / local 本机）
config/self_sources.json   我的源全量清单 + 域名档案（收编 / 自建；不含 cookies）
scripts/build.py           探活、域名自愈 + 生成分类清单
output/video.json          影视 / 动漫清单（{"sites":[...]}，可直接订阅导入）
output/novel.json          小说清单（{"sources":[...]}）
output/comic.json          漫画清单（{"sources":[...]}）
output/status.json         探测状态、域名迁移记录与数量统计
.github/workflows/update.yml  GitHub Actions 定时更新
```

## 更新规则

- `auto` 组：依次尝试 `home` 与 `mirrors`，跟随跳转验证搜索关键词；成功后回写 `lastGood`。
- `local` 组：云端 Actions 不探活，直接使用 `lastGood`；本机运行时正常探活。
- 自有源：逐个探测 `origin` / `ext.api` / `ext.base`，并依次尝试档案里的 `mirrors`、`domains`。
  - 站方用 301/302 跳到新域名：自动换域名，并把 `origin` 和 `ext` 中同一主域名下的地址一起迁移（路径与 query 不变）。
  - 探活失败：保留原地址并标记 `stale`，不会因临时网络问题删源。
  - 老域名彻底失联、既不跳转也不在档案里：无法自动发现新域名，需要手动补充 `mirrors` / `domains`。
  - 接口路径、HTML 结构、JS 规则、签名算法变化：不会自动改写规则，需要更新对应源配置。
- 新增源：往 `config/sites.json` 或 `config/self_sources.json` 加条目后提交，Actions 会自动重新生成。