# Corrección de código y mejoras – Reservas (RF-02) y Retiro Rápido (RF-01)

Proyecto KING-TOYS · Evaluación 4 · Enfoque ISO/IEC 27000 (integridad, trazabilidad y validación de entradas)

## 1. Cómo se detectaron los problemas

Se revisó `reservas.py`, `ventas.py` y `database/ventas_tablas.sql`, y se ejecutaron pruebas de sondeo sobre el prototipo original.
Resultado: la autenticación, el CSRF, la transacción de stock, la doble aprobación, la inyección SQL y la validación del usuario de Instagram **ya funcionaban bien**. Se encontraron 4 problemas reales.

## 2. Tabla de correcciones

| ID prueba | Tipo | Problema detectado | Corrección realizada | Resultado al repetir la prueba |
|---|---|---|---|---|
| CP-R01 | Validación de datos | Un PDF válido con nombre sin letras latinas (`日本語.pdf`, `комп.pdf`) era rechazado con "El comprobante debe ser PDF, PNG o JPG". | La extensión se toma del nombre original; `secure_filename()` ya no decide la validez. El archivo sigue guardándose con nombre aleatorio. | Aprobada (302, reserva creada). |
| CP-R02 | Seguridad / integridad | El mismo comprobante podía respaldar dos reservas distintas (dos retiros con un solo pago). | Se guarda la huella SHA-256 del archivo y se rechaza si ya existe en una reserva vigente. Índice único parcial en la BD como segunda barrera. | Aprobada (400 "ya fue utilizado", stock sin descontar). |
| CP-R03 | Funcional | Regresión de CP-R02: si la reserva fue rechazada, su comprobante debe poder reutilizarse. | El índice y la consulta excluyen reservas en estado `rechazada`. | Aprobada. |
| CP-R04 | Seguridad / trazabilidad | El retiro no registraba qué vendedor entregó el producto. | Nueva columna `retirada_por`, completada con el usuario de la sesión. | Aprobada. |
| CP-R05 | Seguridad / trazabilidad | No había registro de auditoría de crear, aprobar/rechazar y retirar. | Logger `kingtoys.auditoria` con evento, reserva y vendedor; los intentos inválidos salen como WARNING. | Aprobada. |
| CP-R06 | Flujo | Regresión: una reserva pendiente no se entrega y una retirada no se entrega dos veces. | Sin cambio de lógica; solo se agregó prueba. | Aprobada. |
| CP-R07 | Seguridad básica | Regresión: sin sesión no se accede a reservas, comprobantes ni acciones. | Sin cambio; solo se agregó prueba. | Aprobada. |
| CP-R08 | Integridad | Las bases creadas con la versión anterior no tenían las columnas nuevas. | `migrar_bd()` agrega las columnas con `ALTER TABLE` sin perder datos y es idempotente. | Aprobada. |

## 3. Antes y después (ejecución real de las pruebas)

- **Antes** (código original + pruebas nuevas): 11 pruebas, **4 fallas y 2 errores** (CP-R01, R02, R04, R05, R08 y el error de columna en CP-R06).
- **Después** (código corregido): 11 pruebas, **OK**.

Comando: `python -m unittest discover -s tests -v`

Ejemplo CP-R02 (mismo archivo, dos clientes):

| Antes | Después |
|---|---|
| Reserva 1: 302 · Reserva 2: 302 · 2 reservas, stock 10 | Reserva 1: 302 · Reserva 2: 400 «Este comprobante ya fue utilizado…» · 1 reserva, stock 11 |

## 4. Relación con ISO 27000 y OWASP

Referencia orientativa, confirma los números de control con tu bibliografía.

| Corrección | Aspecto ISO/IEC 27001 (Anexo A 2022) | OWASP Top 10 (2021) |
|---|---|---|
| Comprobante duplicado (CP-R02/R03) | Integridad de la información | A04 Diseño inseguro (lógica de negocio) |
| Validación de extensión (CP-R01) | A.8.28 Codificación segura / validación de entradas | A03 Inyección y validación de entradas |
| Quién retiró + auditoría (CP-R04/R05) | A.8.15 Registro de actividades (trazabilidad) | A09 Fallas de registro y monitoreo |
| Migración de BD (CP-R08) | Integridad y control de cambios (A.8.32) | — |

## 5. Mejoras que NO se implementaron (para citar como trabajo futuro)

- Las reservas pendientes retienen stock sin vencimiento: un cliente podría bloquear stock indefinidamente.
- `venta.id_vendedor` sigue en NULL (la sesión guarda un nombre de usuario, no un ID numérico).
- No hay límite de intentos en el login (OWASP A07).
- Un mismo vendedor puede crear y aprobar su propia reserva (segregación de funciones, A.5.3); hoy hay un único usuario.

## 6. Limitaciones

Las pruebas usan el cliente de pruebas de Flask. Para el informe necesitas capturas reales del sistema corriendo (mensaje "ya fue utilizado", reserva retirada y el registro de auditoría en la consola).

## 7. Archivos modificados

`reservas.py`, `ventas.py`, `database/ventas_tablas.sql` y `tests/test_reservas_correcciones.py` (nuevo).
