import os
import re
import socket

def obtener_ips_sip_ami(internos: list[str]) -> dict[str, str]:
    """
    Consulta el AMI de Issabel para una lista de internos SIP y devuelve
    un diccionario {sip: ip_registrada}.
    """
    ami_host = os.getenv("AMI_HOST", "192.168.15.102")
    ami_port = int(os.getenv("AMI_PORT", 5038))
    ami_user = os.getenv("AMI_USER", "")
    ami_secret = os.getenv("AMI_SECRET", "")

    if not internos or not ami_user:
        return {}

    ips_encontradas = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(3.0)

    try:
        sock.connect((ami_host, ami_port))
        sock.recv(1024)

        login_cmd = (
            f"Action: Login\r\n"
            f"Username: {ami_user}\r\n"
            f"Secret: {ami_secret}\r\n"
            f"Events: off\r\n\r\n"
        )
        sock.sendall(login_cmd.encode("utf-8"))
        resp_login = sock.recv(4096).decode("utf-8", errors="ignore")
        if "Response: Success" not in resp_login:
            return {}

        for interno in internos:
            cmd = f"Action: SIPshowpeer\r\nPeer: {interno}\r\n\r\n"
            sock.sendall(cmd.encode("utf-8"))

            buffer = ""
            while True:
                chunk = sock.recv(4096).decode("utf-8", errors="ignore")
                if not chunk:
                    break
                buffer += chunk
                if "VoiceMailbox:" in buffer or "Response: Error" in buffer:
                    break

            match = re.search(r"Address-IP:\s*(\d+\.\d+\.\d+\.\d+)", buffer)
            if match:
                ips_encontradas[str(interno)] = match.group(1)

    except Exception as e:
        print(f"[AMI] Error consultando IPs: {e}")

    finally:
        try:
            sock.sendall(b"Action: Logoff\r\n\r\n")
            sock.close()
        except Exception:
            pass

    return ips_encontradas