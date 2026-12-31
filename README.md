# 告你系列开发版

在已登记的 iPhone 或 iPad 上用 Safari 打开 [安装页面](https://fanciazhang.github.io/tellyouwhat-releases/)，选择需要的版本。

[Releases](https://github.com/FanciaZhang/tellyouwhat-releases/releases) 提供 Ad Hoc 安装包和 SHA-256 校验值。下载链接公开，只有签名时已包含的设备才能安装。开发版使用独立的 App 身份。

## 发布约定

每个构建独立发布，标签格式为 `应用-版本号-构建号`，例如 `journal-1.0-84`。发布时使用已完成签名和交付检查的开发包。IPA 只作为 Release 附件上传。应用源码、证书私钥、测试数据和内部交付记录留在各自的私有环境。

## 准备新版本

在 macOS 上使用 Python 3.11 或更高版本、Xcode 和已登录的 GitHub CLI。先在对应 App 的发布流程里完成签名、嵌入目标、环境和服务可用性检查。确认本仓库的 main 已同步，工作区干净。使用交付记录中核验过的 SHA-256 运行以下命令。

```sh
python3 prepare.py /path/to/verified.ipa "$VERIFIED_SHA256"
```

脚本会读取已签名 IPA 的标识与版本，创建或复用对应的预发布草稿，核对 GitHub 附件的大小与摘要，然后生成安装页。核对输出后，提交并推送首页及该标签目录。等待 GitHub Pages 部署成功，再运行 `gh release edit "$TAG" --draft=false` 发布对应草稿，其中 `TAG` 为脚本输出的标签。发布后从安装页跟随清单，匿名验证分段下载和整包摘要。

公开的 Ad Hoc 包内含已登记设备的标识。只分发已获准公开下载的开发包，安装链接仅分享给相关测试人员。
