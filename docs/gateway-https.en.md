# Connect to your HTTPS gateway

Open the browser origin configured for your installation and append `/workbench/`. For a proxy or port forward, allow the exact scheme, hostname and port in the private site profile and provide a certificate covering that hostname or IP. Anonymous HTTP bookmarks redirect to HTTPS. Use HTTPS directly for sign-in, API writes and uploads.

On an existing installation, change `network.research.browser_origins` in `configs/project/site.local.json` on the research host, then deploy. A deployment keeps that file and ignores the one in the checkout. With the default `release_ca` mode in `configs/project/ingress.json` it issues a certificate for the research address and every approved origin. With `provided_tls` you supply the certificate. If the deployment reports `already_installed`, it did not restart the gateway. Restart `dozo-sim-viewer` to load the new origin.

In `release_ca` mode the gateway certificate is valid for 180 days, and only a deployment renews it: deploy again within its last 21 days, or after it has ended, and the gateway gets a new certificate from the same CA. To see the end date on the research host, run `openssl x509 -enddate -noout -in var/dozo/private/pki/current/chain.pem` in the installation root. A gateway that starts in the last 21 days or later writes a warning with the end date to its log, `journalctl -u dozo-sim-viewer`. The periods are settings in [ingress.json](configuration.en.md#gateway-certificate).

## Establish trust

If your site uses a private CA, obtain its public certificate from the administrator and confirm its fingerprint over an independent trusted channel. Configure client trust for your site using that certificate. The CA private key and gateway private key belong on the installation. Inspect the supplied public certificate with:

```bash
openssl x509 -in "$DOZO_CA_CERT" -noout -subject -fingerprint -sha256
```

For a domain you control, a reverse proxy can also serve a publicly trusted certificate. [Installation](deployment.md)
