# 连接自己的 HTTPS 网关

打开安装时配置的浏览器地址，并在路径后加 `/workbench/`。反向代理或端口转发需要把实际协议、主机名和端口加入私有站点配置，并确保服务证书包含此主机名或地址。旧的匿名 HTTP GET 链接会重定向到 HTTPS，客户端应直接通过 HTTPS 进行登录和写入。

修改已有安装时，在研究主机上编辑 `configs/project/site.local.json` 中的 `network.research.browser_origins`，然后部署。部署会保留该文件，不采用源码目录中的同名文件。`configs/project/ingress.json` 默认使用 `release_ca` 模式，部署会为研究主机地址和全部已登记来源签发证书。使用 `provided_tls` 模式时由你提供证书。如果部署返回 `already_installed`，网关没有重启。请重启 `dozo-sim-viewer` 以载入新来源。

在 `release_ca` 模式下，网关证书的有效期为 180 天，只有部署会续期：在最后 21 天内或到期后重新部署，网关就会获得由同一 CA 签发的新证书。要查看到期日期，请在研究主机的安装根目录运行 `openssl x509 -enddate -noout -in var/dozo/private/pki/current/chain.pem`。网关如果在最后 21 天内或到期后启动，会在日志 `journalctl -u dozo-sim-viewer` 中写入包含到期日期的警告。这些期限是 [ingress.json](configuration.zh-CN.md#网关证书) 中的设置。

## 核验信任

若使用私有 CA，由本站管理员通过独立可信渠道提供 CA 公钥证书和指纹。先核对实际证书，再在客户端设置所需的信任。CA 私钥及网关私钥保存在安装环境。用以下命令查看提供给客户端的证书。

```bash
openssl x509 -in "$DOZO_CA_CERT" -noout -subject -fingerprint -sha256
```

对于自有域名，也可使用浏览器认可的公共证书并配置反向代理。[安装指南](deployment-guide.zh-CN.md)
