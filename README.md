# 告你系列开发版

在已登记的 iPhone 或 iPad 上用 Safari 打开 [安装页面](https://fanciazhang.github.io/tellyouwhat-releases/)，选择 App 和版本。

[Releases](https://github.com/FanciaZhang/tellyouwhat-releases/releases) 提供 Ad Hoc 安装包和 SHA-256 校验值。页面与附件均可公开下载，设备须在签名时已登记才能安装。**包内的描述文件包含登记设备的标识**，仅分发已获准公开的开发包。不要在此仓库上传 App 源码、签名私钥、测试数据、设备列表或内部交付记录。

## 从 App 仓库交付

在受信任的 Mac 上使用 Python 3.11 以上版本、Xcode、Git 和已登录的 GitHub CLI。将 `TELLYOUWHAT_RELEASES` 设为本仓库已审阅的本地副本路径。在私有 App 仓库根目录执行对应入口，共用本仓库的 `publish.py`。开发者只需在发布时有写入本仓库的权限。生成的安装链接无需登录。

| App | 入口 | 私有交付记录 | 测试网关 |
| --- | --- | --- | --- |
| 告你手记 journal | `scripts/publish-adhoc` | checks.json | 需要 |
| 告你健康 health | `Scripts/CI/publish-adhoc` | delivery-manifest.json | 需要 |
| 告你生日 birthday | `Scripts/CI/publish-adhoc` | delivery-manifest.json | 跳过 |
| 告你相册 albums | `scripts/publish-adhoc` | 交付验证.json 或 checks.json | 跳过 |

1. 按各 App 的流程核对获准的源码、测试结果、Debug 开发环境、主包和所有嵌入目标的签名及隔离。只使用最终 Ad Hoc 导出包。私有 preview、直接装机、TestFlight 和正式版流程都不会触发这里的公开发布。
2. 健康和生日从同一次成功的私有 preview 取回 `export/*.ipa`、`adhoc-verification.json` 和 `delivery-manifest.json`，后两者同目录。核对原 CI 和 preview 的运行编号、尝试编号及提交。保留带点的完整构建号。
3. 手记和相册的本地检查记录应来自实际验收，含 `verified=true`、`ipaSHA256` 及 `source` 下的 `source_commit`、`source_tree`、`configuration=Debug`、`version`、`build`。相册也可直接用已有的交付验证记录，含 `source` 完整提交号、`configuration`、`version`、`build`、`ipaSHA256`、`registeredDeviceCount` 和 `simulatorRegressionTestsPassed`。勿根据待上传文件临时补造验收结果。
4. 在本地校验后，手记和健康按后端操作手册放行测试构建号，核实公网测试 API 并保留回执。生日和相册省略 `--admission`。

手记和相册在已批准提交的干净工作树中使用下列命令完成本地打包。需要本机的 `xcqueue`、XcodeMaintenance、iPhone 17 模拟器以及现有签名配置。使用仓库外尚不存在的私有输出目录，版本参数只用于本次构建。

```sh
scripts/package-adhoc --source "$sha" --version "$version" --build "$build" --output "$out"
ipa="$out/development.ipa"
record="$out/checks.json"
```

默认使用本机已有的签名资源。相册导出时优先选择创建时间最新、开发身份与本机可用分发证书匹配的有效手动 Ad Hoc 描述文件。没有匹配的手动描述文件时沿用 Xcode 自动签名。手记继续使用自动签名。获准让 Xcode 访问开发者账号并更新签名资源时，可给打包命令追加 `--allow-provisioning-updates`。脚本不请求注册新设备。

脚本运行固定的环境测试，按需重复传入 `--only-testing 目标/类/方法` 追加用例。测试通过后归档并导出 Debug Ad Hoc 包，校验签名、环境和源码，再生成私有交付记录。可用时另存 `symbols.zip`。此步骤不安装、不发布，也不代替业务验收。

健康或手记在公开 Release 前还会通过 SSH 调用 TEST 的 `--check-build`，匹配活动源码、镜像和构建名单；不会更改网关配置。设置 `TELLYOUWHAT_TEST_HOST`（已配置的 SSH 目标）和可选的 `TELLYOUWHAT_TEST_KEY`（本地密钥路径），或沿用已有的手记开发会话。使用预先信任的主机密钥。放行回执已过期或无法连接时先核对 TEST，重新取得回执后用原包重试。只读复核带上 `--admission` 也会检查当前网关。

```sh
# entry 取上表的相对路径，sha 为已批准的 App 完整提交号
"$entry" --source "$sha" --ipa "$ipa" --evidence "$record"
# 已获授权的手记或健康，用原导出包和测试放行回执
"$entry" --source "$sha" --ipa "$ipa" --evidence "$record" --admission "$receipt" --publish
# 已获授权的生日或相册
"$entry" --source "$sha" --ipa "$ipa" --evidence "$record" --publish
```

默认只校验本地文件。用 `--verify` 替换 `--publish` 可只读复核已公开的版本。首次接入、排查下载问题时追加 `--full` 匿名整包回下载并核对摘要。日常核对 Release 附件的完整摘要与字节数、Pages 首页和安装页、安装清单、匿名 HEAD 和分段内容。私有回执写入交付记录旁。交付 Safari 安装页，另行记录真机安装、启动与业务验收结果。

## 发布与恢复

- 每个版本使用独立标签，例如 `journal-1.0-84`。仅上传已重新验签的 IPA 到预发布草稿。公开附件并验证匿名下载后，才从临时副本提交安装页、清单、可用图标及首页。Pages 验证通过后再写入 Release 安装链接。不要把 IPA 放进 Git 历史或把跨仓库写入凭据交给 preview。
- 若中断，核对进度后用原包、原记录和相同参数重试。已有同摘要附件会复用，标签冲突或内容不同会停止。若附件已公开但 Pages 尚未就绪，重试会继续生成并核验安装页，最后补上 Release 链接。
- 每个 App 按公开时间保留最近三个受管版本。新版本验证成功才清理更早的相同 App 预发布和对应安装页，保留 Git 标签，跳过草稿和无关附件。清理失败时保留新版本和回执，可重试清理。删除公开附件不能撤回已被下载的副本。
- 新增 App 或嵌入目标时同步修改 `prepare.py` 的身份表、`artifact.py` 的目标和交付记录检查、私有仓库入口与测试。运行 `python3 -B -m unittest test_publish test_package` 可在本地临时 Git 仓库验证，无需真实发布。
