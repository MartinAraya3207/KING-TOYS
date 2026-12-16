import hmac
import logging
import os
import secrets
from datetime import timedelta

from flask import Flask, abort, redirect, render_template, render_template_string, request, session, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash

from ventas import bp as ventas_bp, conectar, inicializar_bd
from reservas import bp as reservas_bp, contar_reservas_pendientes, reservas_recientes


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("KINGTOYS_SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("KINGTOYS_HTTPS", "").lower() == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(minutes=30),
        SESSION_REFRESH_EACH_REQUEST=True,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024 + 128 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    login_csrf = URLSafeTimedSerializer(app.secret_key, salt="kingtoys-login-csrf")

    logging.basicConfig(level=logging.INFO)
    app.register_blueprint(ventas_bp)
    app.register_blueprint(reservas_bp)
    inicializar_bd()
    conn = conectar()
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS sesion_vendedor ("
            "identificador TEXT PRIMARY KEY, revocada INTEGER NOT NULL DEFAULT 0)"
        )
        conn.commit()
    finally:
        conn.close()

    @app.context_processor
    def csrf_context():
        if request.endpoint == "login":
            return {}
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_urlsafe(32)
        return {"csrf_token": session["csrf_token"]}

    @app.before_request
    def require_auth_and_csrf():
        if request.endpoint == "static" or request.endpoint == "login":
            return
        identificador = session.get("identificador_sesion")
        sesion_valida = False
        if identificador and session.get("vendedor"):
            conn = conectar()
            try:
                fila = conn.execute(
                    "SELECT revocada FROM sesion_vendedor WHERE identificador = ?",
                    (identificador,),
                ).fetchone()
            finally:
                conn.close()
            sesion_valida = fila is not None and not fila["revocada"]
        if not sesion_valida:
            session.clear()
            return redirect(url_for("login", next=request.path))
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            token = request.form.get("csrf_token", "")
            if not token or not hmac.compare_digest(token, session.get("csrf_token", "")):
                abort(400)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        error = None
        if request.method == "POST":
            token = request.form.get("csrf_token", "")
            if not token:
                app.logger.warning("login_rechazado motivo=csrf_ausente")
                abort(400)
            try:
                login_csrf.loads(token, max_age=1800)
            except (BadSignature, SignatureExpired):
                app.logger.warning("login_rechazado motivo=csrf_no_coincide")
                abort(400)
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            configured_user = os.environ.get("KINGTOYS_USERNAME", "")
            password_hash = os.environ.get("KINGTOYS_PASSWORD_HASH", "")
            valid = bool(configured_user and password_hash and username and password)
            if valid:
                try:
                    valid = hmac.compare_digest(username, configured_user) and check_password_hash(password_hash, password)
                except (ValueError, TypeError):
                    valid = False
            if valid:
                session.clear()
                session.permanent = True
                identificador = secrets.token_urlsafe(32)
                conn = conectar()
                try:
                    conn.execute(
                        "INSERT INTO sesion_vendedor (identificador) VALUES (?)",
                        (identificador,),
                    )
                    conn.commit()
                finally:
                    conn.close()
                session["vendedor"] = username
                session["identificador_sesion"] = identificador
                session["csrf_token"] = secrets.token_urlsafe(32)
                target = request.args.get("next", "")
                if not target.startswith("/") or target.startswith("//"):
                    target = url_for("home")
                return redirect(target)
            app.logger.warning("Intento de inicio de sesión no válido")
            error = "Usuario o contraseña incorrectos."
        return render_template(
            "login.html",
            error=error,
            csrf_token=login_csrf.dumps(secrets.token_urlsafe(32)),
        )

    @app.route("/", endpoint="home")
    def home():
        return render_template(
            "index.html",
            reservas=reservas_recientes(),
            retiros_pendientes=contar_reservas_pendientes(),
        )

    @app.route('/buscar')
    def buscar():
        termino = (request.args.get('q') or '').strip()[:100]
        busqueda = termino.lstrip('@').strip()
        if len(busqueda) < 3:
            return render_template_string('''
            {% extends "base.html" %}
            {% block content %}
            <div class="glass-panel" style="text-align:center;padding:40px;">
                <h2 style="color:var(--kt-red);margin-bottom:12px;"><i class="fa-solid fa-triangle-exclamation"></i> Búsqueda no válida</h2>
                <p style="color:var(--text-muted);">Ingresa al menos 3 caracteres para buscar productos, usuarios de Instagram o códigos de reserva.</p>
                <a href="/" class="btn-custom btn-outline-custom mt-4">Volver al Dashboard</a>
            </div>
            {% endblock %}''')

        termino_like = busqueda.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        patron = f"%{termino_like}%"
        conn = conectar()
        try:
            productos = conn.execute(
                "SELECT id_producto, nombre, categoria, precio, stock_disponible "
                "FROM producto WHERE nombre LIKE ? ESCAPE '\\' OR categoria LIKE ? ESCAPE '\\' "
                "ORDER BY nombre LIMIT 20",
                (patron, patron),
            ).fetchall()
            reservas = conn.execute(
                "SELECT id_reserva, codigo, usuario_instagram, estado, monto_total "
                "FROM reserva WHERE codigo LIKE ? ESCAPE '\\' OR usuario_instagram LIKE ? ESCAPE '\\' "
                "ORDER BY id_reserva DESC LIMIT 20",
                (patron, patron),
            ).fetchall()
        finally:
            conn.close()

        return render_template_string('''
        {% extends "base.html" %}
        {% block content %}
        <div class="glass-panel" style="margin-bottom:24px;">
            <h2 style="font-family:'Orbitron',sans-serif;font-size:1.1rem;margin-bottom:8px;">
                <i class="fa-solid fa-magnifying-glass" style="color:var(--kt-yellow);"></i> Resultados para: «{{ termino }}»
            </h2>
            <p style="color:var(--text-muted);font-size:0.85rem;">{{ productos|length }} producto(s) y {{ reservas|length }} reserva(s) encontrada(s).</p>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:24px;">
            <div class="glass-panel">
                <h3 style="font-family:'Orbitron',sans-serif;font-size:0.95rem;margin-bottom:16px;color:var(--kt-yellow);">
                    <i class="fa-solid fa-boxes-stacked"></i> Productos en Inventario
                </h3>
                {% if productos %}
                <table style="width:100%;border-collapse:collapse;">
                    <thead><tr style="text-align:left;color:var(--text-muted);font-size:0.75rem;border-bottom:1px solid rgba(255,255,255,0.08);">
                        <th style="padding:8px;">Producto</th><th style="padding:8px;">Precio</th><th style="padding:8px;">Stock</th>
                    </tr></thead>
                    <tbody>{% for p in productos %}
                        <tr style="border-bottom:1px solid rgba(255,255,255,0.04);font-size:0.85rem;">
                            <td style="padding:8px;">{{ p['nombre'] }}<br><small style="color:var(--text-muted);">{{ p['categoria'] }}</small></td>
                            <td style="padding:8px;">{{ p['precio'] | clp }}</td><td style="padding:8px;">{{ p['stock_disponible'] }} und.</td>
                        </tr>{% endfor %}
                    </tbody>
                </table>
                <a href="/caja" class="btn-custom btn-primary-custom mt-3" style="font-size:0.75rem;">Ir a Punto de Venta</a>
                {% else %}<p style="color:var(--text-muted);font-size:0.85rem;">No se encontraron productos con ese término.</p>{% endif %}
            </div>
            <div class="glass-panel">
                <h3 style="font-family:'Orbitron',sans-serif;font-size:0.95rem;margin-bottom:16px;color:var(--kt-yellow);">
                    <i class="fa-brands fa-instagram"></i> Reservas Instagram
                </h3>
                {% if reservas %}
                <table style="width:100%;border-collapse:collapse;">
                    <thead><tr style="text-align:left;color:var(--text-muted);font-size:0.75rem;border-bottom:1px solid rgba(255,255,255,0.08);">
                        <th style="padding:8px;">Código / IG</th><th style="padding:8px;">Estado</th><th style="padding:8px;">Acción</th>
                    </tr></thead>
                    <tbody>{% for r in reservas %}
                        <tr style="border-bottom:1px solid rgba(255,255,255,0.04);font-size:0.85rem;">
                            <td style="padding:8px;"><strong>{{ r['codigo'] }}</strong><br>@{{ r['usuario_instagram'] }}</td>
                            <td style="padding:8px;">{{ r['estado'] | estado_reserva }}</td>
                            <td style="padding:8px;">{% if r['estado'] == 'lista_retiro' %}
                                <a href="/retiro-rapido?q={{ r['codigo'] }}" class="btn-custom btn-primary-custom" style="padding:4px 10px;font-size:0.7rem;">Retirar</a>
                                {% else %}<a href="/reservas" class="btn-custom btn-outline-custom" style="padding:4px 10px;font-size:0.7rem;">Ver</a>{% endif %}
                            </td>
                        </tr>{% endfor %}
                    </tbody>
                </table>
                {% else %}<p style="color:var(--text-muted);font-size:0.85rem;">No se encontraron reservas con ese término.</p>{% endif %}
            </div>
        </div>
        <a href="/" class="btn-custom btn-outline-custom mt-4">Volver al Dashboard</a>
        {% endblock %}''', termino=termino, productos=productos, reservas=reservas)

    @app.route('/inventario')
    def inventario():
        return render_template_string(dummy_template, titulo="Inventario", responsable="Ángel y Benjamín", icon="fa-solid fa-boxes-stacked")

    @app.route('/logout', methods=['POST'])
    def logout():
        identificador = session.get("identificador_sesion")
        if identificador:
            conn = conectar()
            try:
                conn.execute(
                    "UPDATE sesion_vendedor SET revocada = 1 WHERE identificador = ?",
                    (identificador,),
                )
                conn.commit()
            finally:
                conn.close()
        session.clear()
        return redirect(url_for("login"))

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    @app.errorhandler(500)
    def safe_error(error):
        if getattr(error, "code", None) == 500:
            app.logger.exception("Error interno no controlado")
        code = getattr(error, "code", 500)
        return render_template("error.html", code=code), code

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com https://cdnjs.cloudflare.com; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com; script-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        return response

    return app


dummy_template = '''
{% extends "base.html" %}{% block content %}<div class="glass-panel"><h2>Módulo: {{ titulo }}</h2>
<p>Pantalla asignada a <strong>{{ responsable }}</strong>.</p><a href="/" class="btn-custom btn-outline-custom mt-4">Volver al Dashboard</a></div>{% endblock %}'''

app = create_app()

if __name__ == '__main__':
    app.run(debug=False, port=5000)
