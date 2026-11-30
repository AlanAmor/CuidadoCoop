#!/usr/bin/env python3
"""Send operational alerts using CuidadoCoop's configured SMTP account."""

import datetime as dt
from email.message import EmailMessage
import fcntl
import json
import logging
from pathlib import Path
import shutil
import smtplib
import ssl
import subprocess
import time
import urllib.error
import urllib.request

import auto_deploy as deploy
import backup_export

ROOT = Path("/srv/cuidado-coop")
LOG = logging.getLogger("cuidado-monitor")


def command(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, timeout=20).stdout.strip()


def smtp_config(root):
    cache = root / "auto" / "smtp-cache.json"
    query = (
        "SELECT JSON_OBJECT('host',host,'port',puerto,'username',username,'password',password,"
        "'from',remitente_email,'tls',usar_tls+0,'ssl',usar_ssl+0) "
        "FROM configuracion_correo WHERE id=1"
    )
    try:
        raw = command(
            "docker", "exec", "cuidado-coop-db-1", "sh", "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -u root --default-character-set=utf8mb4 '
            '--batch --raw --skip-column-names cooperativa_db -e "$1"', "sh", query,
        )
    except (subprocess.SubprocessError, OSError):
        LOG.warning("Database unavailable; using the last protected SMTP configuration")
        if not cache.exists():
            return None
        return json.loads(cache.read_text(encoding="utf-8"))
    if not raw:
        if cache.exists():
            deploy.clear_pending(cache)
        return None
    config = json.loads(raw)
    if (not config.get("host") or not config.get("username") or not config.get("password")
            or not config.get("port") or not (config.get("tls") or config.get("ssl"))):
        if cache.exists():
            deploy.clear_pending(cache)
        LOG.error("SMTP configuration is incomplete or does not use TLS")
        return None
    if not cache.exists() or json.loads(cache.read_text(encoding="utf-8")) != config:
        try:
            deploy.save_json(cache, config)
        except OSError:
            LOG.error("Could not save SMTP cache; database-outage alerts may be unavailable")
    return config


def send(config, recipient, subject, body):
    message = EmailMessage()
    message["From"] = config.get("from") or config["username"]
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    context = ssl.create_default_context()
    if config["ssl"]:
        server = smtplib.SMTP_SSL(config["host"], config["port"], timeout=20, context=context)
    else:
        server = smtplib.SMTP(config["host"], config["port"], timeout=20)
    with server:
        if config["tls"] and not config["ssl"]:
            server.starttls(context=context)
        server.login(config["username"], config["password"])
        server.send_message(message)


def in_maintenance(root):
    with (root / "auto" / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
        return False


def check_http(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def usage_alert(label, percent, alerts):
    if percent >= 90:
        alerts[label] = f"{label}: uso critico de almacenamiento (90 % o mas)."
    elif percent >= 80:
        alerts[label] = f"{label}: almacenamiento al 80 % o mas."


def collect(root):
    alerts = {}
    disk = shutil.disk_usage(root)
    usage_alert("servidor", int(100 * disk.used / (disk.used + disk.free)), alerts)
    maintenance = in_maintenance(root)
    if not maintenance:
        for label, url in (("CuidadoCoop", "http://127.0.0.1:18080/login"),
                           ("AzulWeb", "http://127.0.0.1:18081/")):
            if not check_http(url) and not in_maintenance(root):
                alerts[label] = f"{label}: el servicio web no responde."
        try:
            status = command("docker", "inspect", "-f",
                             "{{.State.Running}} {{.State.Health.Status}}", "cuidado-coop-db-1")
            if status != "true healthy":
                alerts["database"] = "La base de datos no esta disponible o no esta saludable."
        except (subprocess.SubprocessError, OSError):
            alerts["database"] = "No se pudo comprobar la base de datos."
    try:
        if command("systemctl", "is-active", "nginx.service") != "active":
            alerts["proxy"] = "El proxy web Nginx no esta activo."
    except (subprocess.SubprocessError, OSError):
        alerts["proxy"] = "El proxy web Nginx no esta activo."
    for service, label in (
        ("cuidado-backup.service", "backup"),
        ("cuidado-auto-deploy@cuidado.service", "deploy-cuidado"),
        ("cuidado-auto-deploy@azul.service", "deploy-azul"),
        ("cuidado-certbot-renew.service", "certificate-renewal"),
    ):
        try:
            result = command("systemctl", "show", service, "--property=Result", "--value")
            if result not in ("success", ""):
                alerts[label] = f"Fallo el servicio {service}; revisar el journal."
        except (subprocess.SubprocessError, OSError):
            alerts[label] = f"No se pudo comprobar el servicio {service}."
    try:
        command("openssl", "x509", "-in", "/etc/letsencrypt/live/3.137.19.8/fullchain.pem",
                "-noout", "-checkend", "172800")
    except (subprocess.SubprocessError, OSError):
        alerts["certificate"] = "El certificado vence en menos de 48 horas o no se pudo comprobar."
    copied = root / "auto" / "last-copy.json"
    copy_state = json.loads(copied.read_text(encoding="utf-8")) if copied.exists() else {}
    if "disk_percent" in copy_state:
        usage_alert("computadora", copy_state["disk_percent"], alerts)
    if (root / "auto" / "copy-failed.json").exists():
        alerts["copy-failed"] = "La copia de respaldos a la computadora fallo."
    pending = [name for name in backup_export.completed(root)
               if name > copy_state.get("backup", "")]
    if pending:
        oldest = dt.datetime.strptime(pending[0][:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        if (dt.datetime.now(dt.timezone.utc) - oldest).total_seconds() >= 36 * 3600:
            alerts["copy-delayed"] = "Hay respaldos sin copiar a la computadora desde hace mas de 36 horas."
    return alerts


def main(root):
    alerts = collect(root)
    config = smtp_config(root)
    state_file = root / "auto" / "monitor-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    previous = state.get("alerts", {})
    if alerts == previous and (not alerts or time.time() - state.get("sent_at", 0) < 6 * 3600):
        return
    if config is None:
        LOG.warning("Alerts cannot be emailed until SMTP is configured in the application")
        return
    recipient = json.loads((root / "auto" / "monitor-config.json").read_text(encoding="utf-8"))["recipient"]
    subject = "CuidadoCoop: alerta de infraestructura" if alerts else "CuidadoCoop: servicios recuperados"
    body = "\n".join(sorted(alerts.values())) if alerts else "Las alertas anteriores se han recuperado."
    send(config, recipient, subject, body)
    deploy.save_json(state_file, {"alerts": alerts, "sent_at": time.time()})
    LOG.info("Operational notification sent")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        main(ROOT)
    except Exception as exc:
        LOG.error("Monitoring failed: %s", type(exc).__name__)
        raise SystemExit(1)
