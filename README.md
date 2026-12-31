# 告你系列开发版

在已登记的 iPhone 或 iPad 上用 Safari 打开 [安装页面](https://fanciazhang.github.io/tellyouwhat-releases/)，选择需要的版本。

[Releases](https://github.com/FanciaZhang/tellyouwhat-releases/releases) 提供 Ad Hoc 安装包和 SHA-256 校验值。下载链接公开，只有签名时已包含的设备才能安装。开发版使用独立的 App 身份。

## 发布约定

每个构建独立发布，标签格式为 `应用-版本号-构建号`，例如 `journal-1.0-84`。发布时使用已完成签名和交付检查的开发包。IPA 只作为 Release 附件上传。应用源码、证书私钥、测试数据和内部交付记录留在各自的私有环境。
