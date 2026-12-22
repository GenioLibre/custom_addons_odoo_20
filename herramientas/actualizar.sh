#!/bin/bash
# Baja el código, respalda la base, actualiza el módulo y reinicia Odoo.
# Uso (como root):  bash actualizar.sh [BASE] [MODULOS]
#   BASE     si falta, se usa db_name de la configuración de Odoo.
#   MODULOS  separados por coma; por defecto gl_geniolibre.
set -euo pipefail

SERVICIO=${SERVICIO:-odoo20-geniolibre.service}
RESPALDOS=${RESPALDOS:-/root/respaldos-odoo}
REPO=$(cd "$(dirname "$0")/.." && pwd)

# Todo va en una función: git pull puede cambiar este archivo mientras corre.
main() {
    local base=${1:-} modulos=${2:-gl_geniolibre} usuario carpeta conf="" i respaldo
    local -a comando

    # El mismo comando, usuario y carpeta que usa el servicio.
    read -ra comando <<< "$(systemctl show -p ExecStart --value "$SERVICIO" \
        | sed -n 's/.*argv\[\]=\(.*\) ; ignore_errors=.*/\1/p' | head -1)"
    usuario=$(systemctl show -p User --value "$SERVICIO")
    carpeta=$(systemctl show -p WorkingDirectory --value "$SERVICIO")
    if [ ${#comando[@]} -eq 0 ]; then
        echo "No encuentro el servicio $SERVICIO." >&2
        exit 1
    fi

    if [ -z "$base" ]; then
        for i in "${!comando[@]}"; do
            case ${comando[$i]} in
                -c|--config) conf=${comando[$((i + 1))]:-} ;;
                --config=*) conf=${comando[$i]#--config=} ;;
                -c?*) conf=${comando[$i]#-c} ;;
            esac
        done
        [ -n "$conf" ] && base=$(sed -n 's/^ *db_name *= *//p' "$conf" | tr -d ' \r')
        case $base in
            ""|False|*,*)
                echo "Dime la base:  bash $0 NOMBRE_DE_LA_BASE" >&2
                echo "Bases que hay:" >&2
                (cd / && runuser -u postgres -- psql -Atc \
                    "select '  ' || datname from pg_database where not datistemplate and datname <> 'postgres'") >&2 || true
                exit 1 ;;
        esac
    fi

    echo "== 1/4 Bajando código"
    git -C "$REPO" pull --ff-only

    echo "== 2/4 Respaldando $base"
    install -d -m 700 "$RESPALDOS"
    respaldo="$RESPALDOS/$base-$(date +%Y%m%d-%H%M%S).dump"
    if ! (cd / && runuser -u postgres -- pg_dump -Fc "$base") > "$respaldo"; then
        rm -f "$respaldo"
        echo "No se pudo respaldar $base. No se actualizó nada." >&2
        exit 1
    fi
    # Guarda solo los 5 últimos respaldos de esta base.
    find "$RESPALDOS" -maxdepth 1 -name "$base-[0-9]*-[0-9]*.dump" | sort -r | tail -n +6 | xargs -r -d '\n' rm --

    echo "== 3/4 Actualizando $modulos (Odoo parado)"
    # Pase lo que pase, Odoo vuelve a arrancar.
    trap 'systemctl start "$SERVICIO"' EXIT
    systemctl stop "$SERVICIO"
    [ -d "$carpeta" ] && cd "$carpeta"
    if ! runuser -u "${usuario:-root}" -- "${comando[@]}" -d "$base" -u "$modulos" --stop-after-init --no-http; then
        echo "FALLÓ la actualización. Respaldo: $respaldo" >&2
        exit 1
    fi

    echo "== 4/4 Arrancando Odoo"
    trap - EXIT
    systemctl start "$SERVICIO"
    echo "LISTO. Respaldo: $respaldo"
    exit 0
}

main "$@"
