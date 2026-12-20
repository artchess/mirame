"""Red: probar primero IPv4 cuando un nombre tiene direcciones de los dos tipos.

Hay redes que entregan una dirección IPv6 pero no le dan salida a internet. Python
prueba las direcciones en el orden en que llegan, con IPv6 por delante, y espera a
que cada una falle antes de pasar a la siguiente. En una red así, cada conexión a
YouTube o a la IA tarda de 20 segundos a varios minutos de más, y un análisis que
toma minutos puede tomar horas.

Con IPv4 primero esa espera desaparece. En una red que solo tiene IPv6, el intento
por IPv4 falla al instante y se sigue con IPv6: no se pierde nada.
"""

from __future__ import annotations

import socket

_original = socket.getaddrinfo


def _ipv4_primero(*args, **kwargs):
    # Orden estable: dentro de cada familia se conserva el orden que dio el sistema.
    return sorted(_original(*args, **kwargs), key=lambda direccion: direccion[0] != socket.AF_INET)


def preferir_ipv4() -> None:
    """Desde ahora, todo lo que se conecte desde este proceso (descargas, IA, publicar) prueba IPv4 primero."""
    socket.getaddrinfo = _ipv4_primero
