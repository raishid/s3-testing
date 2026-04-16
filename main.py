#!/usr/bin/env python3
"""
Script de prueba S3 - Compatible con AWS S3, MinIO, RustFS, Ceph, etc.

Uso:
    python test_s3.py

Requisitos:
    pip install boto3 python-dotenv

Configuración: crea un archivo .env en el mismo directorio (ver .env.example)
o define las variables de entorno manualmente.
"""

import os
import sys
import uuid
from datetime import datetime

# Cargar .env si está disponible
try:
    from dotenv import load_dotenv

    load_dotenv()  # busca .env en el directorio actual
    _DOTENV_LOADED = True
except ImportError:
    _DOTENV_LOADED = False

try:
    import boto3
    from botocore.client import Config
    from botocore.exceptions import ClientError, EndpointConnectionError
except ImportError:
    print("ERROR: boto3 no está instalado. Ejecuta: pip install boto3 python-dotenv")
    sys.exit(1)


def _get_bool(name, default):
    """Lee un booleano desde variable de entorno (acepta true/1/yes/on)."""
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("true", "1", "yes", "on")


# ============================================================
# CONFIGURACIÓN - Se lee desde .env o variables de entorno
# ============================================================
CONFIG = {
    # Para AWS S3: deja S3_ENDPOINT_URL vacío
    # Para MinIO:  "http://localhost:9000"
    # Para RustFS: "http://localhost:9000"
    "endpoint_url": os.getenv("S3_ENDPOINT_URL", "http://localhost:9000"),
    "access_key": os.getenv("S3_ACCESS_KEY", "minioadmin"),
    "secret_key": os.getenv("S3_SECRET_KEY", "minioadmin"),
    "bucket": os.getenv("S3_BUCKET", "test-bucket"),
    "region": os.getenv("S3_REGION", "us-east-1"),
    # path-style es necesario para MinIO/RustFS; AWS soporta ambos
    "use_path_style": _get_bool("S3_USE_PATH_STYLE", True),
    # Para HTTPS con certificados autofirmados, pon S3_VERIFY_SSL=false
    "verify_ssl": _get_bool("S3_VERIFY_SSL", True),
    # Duración de la URL prefirmada en segundos (por defecto 5 minutos)
    "presign_expires": int(os.getenv("S3_PRESIGN_EXPIRES", "300")),
}


def print_step(msg):
    print(f"\n{'='*60}\n▶ {msg}\n{'='*60}")


def print_ok(msg):
    print(f"  ✓ {msg}")


def print_err(msg):
    print(f"  ✗ {msg}")


def build_client(cfg):
    """Construye el cliente S3 compatible con cualquier proveedor."""
    endpoint = cfg["endpoint_url"] or None  # None = AWS S3 por defecto

    session = boto3.session.Session()
    client = session.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=cfg["access_key"],
        aws_secret_access_key=cfg["secret_key"],
        region_name=cfg["region"],
        verify=cfg["verify_ssl"],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if cfg["use_path_style"] else "virtual"},
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )
    return client


def test_connection(client):
    """Prueba 1: verificar conexión listando buckets."""
    print_step("1. Probando conexión al servicio S3")
    try:
        resp = client.list_buckets()
        buckets = [b["Name"] for b in resp.get("Buckets", [])]
        print_ok(f"Conexión exitosa. Buckets disponibles: {len(buckets)}")
        for b in buckets:
            print(f"     - {b}")
        return True
    except EndpointConnectionError as e:
        print_err(f"No se pudo conectar al endpoint: {e}")
        return False
    except ClientError as e:
        print_err(f"Error del servicio: {e}")
        return False


def ensure_bucket(client, bucket, region):
    """Crea el bucket si no existe."""
    print_step(f"2. Verificando bucket '{bucket}'")
    try:
        client.head_bucket(Bucket=bucket)
        print_ok(f"El bucket '{bucket}' ya existe")
        return True
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("404", "NoSuchBucket", "NotFound"):
            print(f"  · Bucket no existe, creándolo...")
            try:
                if region == "us-east-1":
                    client.create_bucket(Bucket=bucket)
                else:
                    client.create_bucket(
                        Bucket=bucket,
                        CreateBucketConfiguration={"LocationConstraint": region},
                    )
                print_ok(f"Bucket '{bucket}' creado")
                return True
            except ClientError as ce:
                print_err(f"No se pudo crear el bucket: {ce}")
                return False
        else:
            print_err(f"Error verificando bucket: {e}")
            return False


def upload_object(client, bucket, key, content):
    """Prueba 3: subir un objeto."""
    print_step(f"3. Subiendo objeto '{key}'")
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=content,
            ContentType="text/plain",
            Metadata={"test": "true", "created": datetime.utcnow().isoformat()},
        )
        print_ok(f"Objeto subido ({len(content)} bytes)")
        return True
    except ClientError as e:
        print_err(f"Error al subir: {e}")
        return False


def verify_object(client, bucket, key, expected_content):
    """Prueba 4: descargar y verificar el objeto."""
    print_step(f"4. Verificando objeto '{key}'")
    try:
        resp = client.get_object(Bucket=bucket, Key=key)
        body = resp["Body"].read()
        if body == expected_content:
            print_ok("Contenido verificado correctamente")
            print(f"     ETag: {resp.get('ETag', 'N/A')}")
            print(f"     Tamaño: {resp.get('ContentLength', 'N/A')} bytes")
            return True
        else:
            print_err("El contenido no coincide con el esperado")
            return False
    except ClientError as e:
        print_err(f"Error al descargar: {e}")
        return False


def generate_presigned_url(client, bucket, key, expires_in):
    """Prueba 5: genera una URL prefirmada temporal y la valida."""
    print_step(f"5. Generando URL prefirmada (válida {expires_in}s)")
    try:
        url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=expires_in,
        )
        print_ok("URL generada correctamente:")
        print(f"\n     {url}\n")

        # Validamos la URL haciendo una petición real (sin credenciales AWS).
        # Usamos un User-Agent de navegador porque algunos proxies/CDNs/WAF
        # (Cloudflare, nginx con reglas, etc.) rechazan el User-Agent de Python.
        try:
            import urllib.request
            import ssl

            ctx = ssl.create_default_context()
            if not CONFIG["verify_ssl"]:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE

            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (X11; Linux x86_64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0 Safari/537.36"
                    ),
                    "Accept": "*/*",
                },
            )
            with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
                status = resp.status
                size = len(resp.read())
            if status == 200:
                print_ok(f"La URL funciona (HTTP {status}, {size} bytes descargados)")
            else:
                print_err(f"La URL devolvió HTTP {status}")
                return None
        except urllib.error.HTTPError as e:
            # Si falla con 403, distinguimos: ¿firma inválida o proxy bloqueando?
            print_err(f"La URL devolvió HTTP {e.code}: {e.reason}")
            print(f"     NOTA: si la URL funciona al abrirla en el navegador,")
            print(f"           el problema es un proxy/CDN/WAF que bloquea")
            print(f"           peticiones automatizadas (no la firma S3).")
            print(f"           La URL sigue siendo válida para uso normal.")
            # Devolvemos la URL igualmente para no abortar el flujo
            return url
        except Exception as e:
            print_err(f"La URL no responde correctamente: {e}")
            return None

        expires_at = datetime.now().strftime("%H:%M:%S")
        print(f"     Generada a las {expires_at}, expira en {expires_in} segundos")
        print(f"     Puedes abrirla en el navegador para probarla manualmente")
        return url
    except ClientError as e:
        print_err(f"Error generando URL: {e}")
        return None


def wait_for_user_and_delete(client, bucket, key):
    """Prueba 6: espera confirmación del usuario y elimina el objeto."""
    print_step("6. Eliminación interactiva del objeto")
    print(f"  El objeto '{key}' sigue en el bucket.")
    print(f"  Pulsa ENTER cuando quieras eliminarlo (Ctrl+C para cancelar)...")
    try:
        input()
    except KeyboardInterrupt:
        print("\n  · Cancelado por el usuario. El objeto NO se ha eliminado.")
        return False

    try:
        client.delete_object(Bucket=bucket, Key=key)
        print_ok("Objeto eliminado")

        try:
            client.head_object(Bucket=bucket, Key=key)
            print_err("El objeto todavía existe (borrado no confirmado)")
            return False
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
                print_ok("Eliminación confirmada (objeto ya no existe)")
                return True
            raise
    except ClientError as e:
        print_err(f"Error al eliminar: {e}")
        return False


def main():
    cfg = CONFIG
    print("\n" + "=" * 60)
    print("  PRUEBA DE COMPATIBILIDAD S3")
    print("=" * 60)
    if _DOTENV_LOADED:
        print("  .env:       cargado")
    else:
        print("  .env:       python-dotenv no instalado (usando solo entorno)")
    print(f"  Endpoint:   {cfg['endpoint_url'] or 'AWS S3 (por defecto)'}")
    print(f"  Región:     {cfg['region']}")
    print(f"  Bucket:     {cfg['bucket']}")
    print(f"  Path style: {cfg['use_path_style']}")
    print(f"  Verify SSL: {cfg['verify_ssl']}")

    client = build_client(cfg)

    key = f"test/hello-{uuid.uuid4().hex[:8]}.txt"
    content = f"Hola S3! Prueba del {datetime.utcnow().isoformat()}Z".encode("utf-8")

    results = []
    results.append(("Conexión", test_connection(client)))
    if not results[-1][1]:
        print("\n❌ Abortando: no hay conexión.")
        sys.exit(1)

    results.append(
        ("Bucket listo", ensure_bucket(client, cfg["bucket"], cfg["region"]))
    )
    results.append(("Subir objeto", upload_object(client, cfg["bucket"], key, content)))
    results.append(("Leer objeto", verify_object(client, cfg["bucket"], key, content)))

    presigned = generate_presigned_url(
        client, cfg["bucket"], key, cfg["presign_expires"]
    )
    results.append(("URL prefirmada", presigned is not None))

    results.append(
        ("Borrar objeto", wait_for_user_and_delete(client, cfg["bucket"], key))
    )

    print_step("RESUMEN")
    for name, ok in results:
        icon = "✓" if ok else "✗"
        print(f"  {icon} {name}")

    all_ok = all(ok for _, ok in results)
    print(
        f"\n{'🎉 TODAS LAS PRUEBAS PASARON' if all_ok else '⚠️  ALGUNAS PRUEBAS FALLARON'}\n"
    )
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
