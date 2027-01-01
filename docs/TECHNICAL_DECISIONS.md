# 技术决策索引

以下 ADR 记录当前约束。标记“回溯”的 ADR 是根据源码、Git 演进和 v1.8.3 审计整理，不声称存在未保存的原始会议记录。

| ADR | 决策 |
|---|---|
| [0001](decisions/ADR-0001-keep-sqlite.md) | 保留 SQLite |
| [0002](decisions/ADR-0002-local-filesystem-storage.md) | 使用本地文件系统实体存储 |
| [0003](decisions/ADR-0003-native-frontend.md) | 保留原生前端，不迁移 React/Vue |
| [0004](decisions/ADR-0004-no-uppy-dashboard.md) | 不完整引入 Uppy Dashboard |
| [0005](decisions/ADR-0005-python-multipart.md) | 使用 python-multipart |
| [0006](decisions/ADR-0006-upload-queue-lifecycle.md) | 上传队列独立于页面生命周期 |
| [0007](decisions/ADR-0007-freeze-upload-target.md) | 入队时冻结目标目录 |
| [0008](decisions/ADR-0008-local-dom-updates.md) | 进度和反馈采用局部 DOM 更新 |
| [0009](decisions/ADR-0009-stable-ids-and-tokens.md) | 保持 ID 与分享 Token 兼容 |
| [0010](decisions/ADR-0010-non-root-systemd.md) | systemd 使用专用非 root 用户 |
| [0011](decisions/ADR-0011-caddy-site-fragment.md) | Caddy 使用独立站点片段 |
| [0012](decisions/ADR-0012-python-virtualenv.md) | 部署使用 Python 虚拟环境 |
| [0013](decisions/ADR-0013-grouped-manual-order.md) | 按目录、分类和类型持久化手动顺序 |
| [0014](decisions/ADR-0014-transactional-logical-moves.md) | 事务化逻辑移动与冲突策略 |
| [0015](decisions/ADR-0015-sortablejs-progressive-interaction.md) | 桌面 SortableJS 与移动端顺序按钮 |
| [0016](decisions/ADR-0016-dx-wp-brand-and-design-system.md) | 采用 dx-wp 展示品牌与零框架线性 SVG 设计系统 |
| [0017](decisions/ADR-0017-csrf-rate-limit-and-security-headers.md) | 会话绑定 CSRF 防护、登录失败限速与分层安全响应头 |
| [0018](decisions/ADR-0018-unified-naming-conflicts-and-manual-backup-tools.md) | 统一同名冲突业务规则、Schema 版本管理与独立巡检/手动备份工具 |
| [0019](decisions/ADR-0019-version-rollover-and-backup-lock.md) | 自定义版本进位规则、跨进程备份一致性锁与共存安装保护 |

新决定应创建下一个编号 ADR，说明问题、证据、方案、取舍和兼容影响；不要事后重写已接受 ADR 来掩盖变化，应新增 superseding ADR。

### v2.1.0-rc.1 架构决策记录（ADR）

- [ADR-0020：轻量双角色多用户、256 位密钥认证、跨用户管理与默认私密规则](decisions/ADR-0020-multiuser-key-auth-and-privacy.md)
- [ADR-0021：单文件偏移量断点续传、配额与低资源备份优化](decisions/ADR-0021-resumable-chunked-upload-and-low-resource.md)
- [ADR-0022：版本化 `/api/v1/*` Bearer REST API 与零依赖官方 CLI `client/dxwp.py`](decisions/ADR-0022-versioned-api-v1-and-dxwp-cli.md)
- 成熟产品与协议调研记录：[docs/RESEARCH_V2_1.md](RESEARCH_V2_1.md)

- [ADR-0023：登录密钥与分享生命周期解耦、公网大文件传输优化及备份加固](decisions/ADR-0023-key-share-lifecycle-and-public-transfer-hardening.md)

- [ADR-0024：普通用户访问密钥 AES-256-GCM 加密保存与独立主密钥隔离](decisions/ADR-0024-encrypted-viewable-user-api-keys.md)
- [ADR-0025：基于 History API 的 URL 状态同步、多标签页隔离与局部刷新机制](decisions/ADR-0025-history-api-state-routing-and-multitab-isolation.md)

- [ADR-0026：API 根地址只读文档入口、纯密钥 ENV 文件与极简 AI 接入体系](decisions/ADR-0026-api-root-docs-pure-key-env-and-ai-onboarding.md)
- [ADR-0027：单归档完整迁移备份自动包含内部加密主密钥](decisions/ADR-0027-single-archive-full-migration-backup.md)
