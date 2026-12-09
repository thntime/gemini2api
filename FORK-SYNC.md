# 上游同步说明（fork 专属）

本文件只存在于 `thntime/gemini2api`，上游没有同名文件，合并上游时不会冲突。

- 本仓库：`thntime/gemini2api`（fork）
- 上游：`xwteam/gemini2api`

## 为什么要门禁

`main` 上有 fork 独有提交（视频生成等二次开发）。如果跟着上游每个提交走，几乎每天都要人工解一次冲突。所以**只在上游发布新版本 tag 时才同步一次**，把冲突收敛到版本边界上。

## 机制

工作流：[`.github/workflows/sync-upstream.yml`](.github/workflows/sync-upstream.yml)

| 环节 | 做法 |
| --- | --- |
| 触发 | 每天北京时间 09:43 定时 + 手动 `workflow_dispatch` |
| 版本门禁 | 取上游最新 `v*` tag（`sort -V` 判版本序）；该 tag 已是 `main` 的祖先就跳过，不重复合并 |
| 合并 | `git merge --no-ff upstream/main`，提交信息 `merge: 同步上游 <tag>` |
| 质量门禁 | 合并后在合并结果上跑 `ruff check .` + `pytest`（与 `ci.yml` 同一道门槛） |
| 成功 | 直接推 `main`；若存在 `sync-upstream` label 的 open issue 则自动评论并关闭 |
| 失败 | 冲突或门禁红 → **撤销本地合并、`main` 不动**，开/追加一个 `sync-upstream` issue 留痕 |

失败留痕按 issue 去重：同一个同步问题只维护一个 open issue，重复失败只追加评论，不会每天刷一条。

## 日常操作

```bash
# 手动跑一次同步（消耗 Actions 额度，按需）
gh workflow run sync-upstream.yml --repo thntime/gemini2api

# 看最近运行
gh run list --repo thntime/gemini2api --workflow sync-upstream.yml --limit 5

# 看同步遗留的 issue
gh issue list --repo thntime/gemini2api --label sync-upstream --state open
```

本地手动同步（不走 Actions）：

```bash
git fetch upstream --tags --force --prune
git merge --no-ff upstream/main
ruff check . && pytest        # 门禁
git push origin HEAD:main
```

## 冲突了怎么办

1. 打开 `sync-upstream` label 的 open issue，里面列了冲突文件。
2. 本地按上面的命令合并、解决冲突、`git add` + `git commit`。
3. 跑门禁，通过后推 `main`。
4. 下一次定时同步成功时会自动关掉这个 issue。

## 两个要知道的取舍

1. **`VERSION` 会被上游覆盖。** 同步到上游 v1.6.62 后，`VERSION` 就是 `1.6.62`，但 `main` 上仍带着 fork 独有提交。fork 自己要发版（打 tag 走 `docker-publish.yml`）时需要单独 bump，别让版本号骗人。
2. **只按 tag 同步，不追上游未发布的提交。** 上游 `main` 在两次发布之间的提交不会进 fork，这是刻意设计——要提前跟上游，就手动 `git merge upstream/main`。
