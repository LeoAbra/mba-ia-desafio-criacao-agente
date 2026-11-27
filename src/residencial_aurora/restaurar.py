"""Restaura reservas e visitantes ao estado inicial de `dados/`.

As sessões (conversas) são mantidas. Os códigos de reserva já emitidos também
são mantidos, para que um código novo nunca repita um antigo.
"""

from . import banco


def main() -> None:
    banco.restaurar()
    print("Reservas e visitantes restaurados a partir de dados/ (sessoes mantidas).")


if __name__ == "__main__":
    main()
