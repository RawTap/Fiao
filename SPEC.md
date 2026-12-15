# Proyecto Hackatón México 2026: Bazar en 1 Foto + CoDi (Pey) — v2 (post-auditoría)

> [!NOTE]
> Documento de validación de arquitectura v2 tras auditoría técnica externa y verificación directa en `docs.pey.mx`. Cierre de entregas en `pey.build`: **15 de diciembre de 2026, 23:59 (hora CDMX, UTC−6)**; resultados: **19 de diciembre de 2026**. *(El registro previo del proyecto en `pey.build` ya está completado.)*

---

## Cambios tras la auditoría

| Tema | Antes (v1) | Ahora (v2) | Estado de verificación |
| :--- | :--- | :--- | :--- |
| **Endpoint CoDi Push y evento** | `POST /codi/push` | `POST /codi/pn`, `phoneNumber` (10 dígitos), evento `codi.pn.payment_received` | Parcial: `phoneNumber` (10 dígitos) confirmado en `docs.pey.mx`; ruta `/codi/pn` y evento *(según auditoría; confirmar con curl)* |
| **QR reutilizable** | 1 cobro = 1 `transaction_id` | Un QR puede pagarse más de una vez antes de expirar → nueva tabla hija `pagos_webhook` | **Confirmado** en `docs.pey.mx` |
| **Campos Pey y vigencia** | `numRef` numérico, apartado 5–10 min, empate solo por `numRef` | `numRef` `string` (`^[0-9]{1,7}$`), `expiration >= 360` s (6 min), empate por `metadata.externalMetadata.cobro_id`, QR dibujado en browser desde `qrString` | `numRef` string y `expiration: 360` confirmados en `docs.pey.mx`; mínimo 360 s y `metadata.externalMetadata` *(según auditoría; confirmar con curl)* |
| **Modo Demo vs validación** | Comparaba webhook vs `monto` único | `cobros` guarda `monto_visual_centavos` y `monto_cobrado_centavos` (en Modo Demo = `1`); webhook valida contra `monto_cobrado_centavos` | Corrección interna de diseño |
| **Concurrencia y `stock`** | `stock > 1` mezclado con `apartado`; 1 transacción | MVP fija `stock = 1` (`stock > 1` a stretch); cobro dividido en `tx1 (BEGIN IMMEDIATE)` → HTTP Pey → `tx2`; `WAL` + `--workers 1` | Corrección interna de diseño |
| **Reconciliación activa** | `GET` genérico por confirmar | QR vía `GET /transaction/codi/qr/:id`; Push vía `GET /transaction/bank-account/:id` | *(Según auditoría; confirmar con curl)* |
| **Pipeline CV** | YOLO-World/YOLOE + MobileSAM en fallback | YOLO-World descartado (solo cajas); **YOLO-seg** agnóstico ONNX `imgsz=640`; caja manual sin SAM (4 vértices); SAM y YOLOE-seg a stretch/opcional | Confirmado: YOLO-World no segmenta |
| **Hosting Railway** | "Railway no se duerme" (sin especificar plan) | **Railway Hobby (\$5 USD/mes) obligatorio** con App Sleeping desactivado (Free/Trial duermen); mantener hasta 19 dic (ideal 31 ene 2027) | Confirmado en auditoría |
| **Reglas y seguridad** | Pesos `~` en rúbrica; sin lista de integrantes ni sección seguridad | Pesos exactos (`30/25/15/15/15`), lista de integrantes en checklist, nota fiscal/AGPL-3.0 y sección dedicada de seguridad | Confirmado en auditoría |

---

## 1. Resumen y Nombre Provisional

**En una frase:** Aplicación web móvil que convierte **una sola fotografía** de una mesa de bazar universitario en un catálogo interactivo con cobro directo por **CoDi® (QR y Push)** vía la API de Pey, marcando cada artículo como **VENDIDO** en tiempo real únicamente cuando el webhook confirma el pago bancario.

* **Opciones de nombre provisional:** `FotoPuesto` (recomendado, claro y local) o `BazarSnap`.
* **Regla oficial:** El nombre del proyecto **no** debe incluir `"pey"` ni `"CoDi"` como si fuera un producto oficial (infracción = descalificación en cualquier etapa).

---

## 2. El Problema y la Propuesta de Valor

### Dolor real en bazares universitarios
* **Sin terminal bancaria:** Los estudiantes emprendedores no cuentan con TPV ni quieren absorber comisiones de pasarelas tradicionales.
* **Efectivo y cambio:** Limita las ventas cuando los compradores no traen billetes chicos o efectivo.
* **Transferencias lentas y comprobantes falsos:** El mayor punto de fricción es la verificación. Con fila de clientes enfrente, el vendedor no puede revisar su app bancaria cada minuto y queda expuesto a capturas de pantalla editadas o transferencias canceladas.
* **Subir catálogo da flojera:** Fotografiar, recortar y publicar 20–30 artículos uno por uno toma demasiado tiempo para un evento de un solo día.

### Propuesta de valor
* **1 foto → puesto en línea en 30 segundos:** La visión por computadora segmenta todos los objetos de la mesa de golpe.
* **Cero comprobantes falsos:** El artículo **solo pasa a VENDIDO** cuando llega el webhook firmado de Pey confirmando la transferencia real en Banxico.
* **0% comisión por CoDi:** El dinero cae directo a la cuenta bancaria configurada.

---

## 3. Usuarios y Flujos Principales

### Flujo del Vendedor
1. Abre la web desde su celular y toma o sube una foto de su mesa (`capture="environment"`).
2. El backend segmenta los objetos automáticamente y devuelve los polígonos sobre la imagen.
3. Si faltó algún artículo o salió mal recortado, dibuja un recuadro rápido para agregarlo (se guarda como polígono de 4 vértices).
4. Toca cada recorte para asignar **nombre y precio** (`stock` fijo en `1` en el MVP).
5. Presiona **Publicar** → obtiene un **link público** y un **QR del puesto** listo para imprimir o mostrar en mesa, además de una URL privada con `edit_token` para ver su panel de ventas en vivo.

### Flujo del Comprador
1. Escanea el QR de la mesa o abre el link público del puesto.
2. Ve la foto original del puesto con polígonos interactivos encima (`disponible` / `apartado` / `vendido`).
3. Toca uno o más artículos disponibles y elige método de pago: **CoDi QR** o **CoDi Push** (ingresando su número celular de 10 dígitos).
4. Autoriza la transferencia en su app bancaria.
5. En segundos, el webhook confirma el pago y tanto su pantalla como la de todos los demás compradores y el vendedor muestran el artículo tachado como **VENDIDO**.

### Secuencia del Cobro y Confirmación

```mermaid
sequenceDiagram
  actor C as Comprador
  participant API as FastAPI + SQLite
  participant PEY as "api.pey.mx"
  actor B as App Bancaria
  actor V as Vendedor

  C->>API: "POST /api/cobros (items, metodo)"
  API->>API: "tx1 BEGIN IMMEDIATE: libera vencidos, aparta y crea cobro 'creando'"
  API->>PEY: "POST /codi/qr o /codi/pn (numRef, expiration>=360, metadata)"
  PEY-->>API: "qrString o id de cobro"
  API->>API: "tx2: cobro 'pendiente' (o libera si falla)"
  API-->>C: "Dibuja QR en browser o confirma envío Push"
  C->>B: Autoriza pago CoDi
  B-->>PEY: Liquidación Banxico
  PEY->>API: "POST /webhooks/pey (Standard Webhooks)"
  API->>API: "Verifica firma raw, monto_cobrado e idempotencia en pagos_webhook"
  API->>API: "Marca cobro pagado e items vendidos"
  loop Polling cada 2s (se detiene al terminar)
    C->>API: "GET /api/cobros/{id}"
    V->>API: "GET /api/puestos/{id}/ventas"
  end
  API-->>C: Confirmación de pago
  API-->>V: "Alerta + objeto VENDIDO en vivo"
```

---

## 4. Alcance Congelado (MVP vs. Fuera de Alcance)

> [!IMPORTANT]
> Con menos de 48 horas hasta el cierre del 15 de diciembre, cualquier funcionalidad fuera del MVP compromete la estabilidad de la demo.

| Categoría | Incluye |
| :--- | :--- |
| **MVP (Obligatorio)** | • Subida de foto + segmentación automática con YOLO-seg ONNX + fallback manual de recuadro (polígono de 4 vértices).<br>• Edición rápida de nombre y precio (`stock = 1`).<br>• Vista pública con `<svg>` clicable (`disponible` / `apartado` / `vendido`).<br>• Carrito simple (1 o más artículos en un solo cobro) con **CoDi QR** (renderizado en browser desde `qrString`) y **CoDi Push** (`POST /codi/pn`).<br>• Apartado temporal atómico ($\ge 360$ s) sincronizado con la expiración de Pey.<br>• Webhook verificado + registro en `pagos_webhook` + actualización en vivo por polling cada 2 s.<br>• **2 puestos de ejemplo precargados** para que el jurado pruebe sin tomar fotos.<br>• **Modo demo visible** (muestra precio visual del producto, pero cobra \$0.01 MXN reales). |
| **Fuera de Alcance** | • Pagos con tarjeta / Stripe.<br>• Marketplace multi-vendedor con cuentas bancarias o API keys independientes por usuario.<br>• Registro, login o contraseñas (se sustituye por `edit_token` secreto en URL).<br>• App móvil nativa (iOS/Android).<br>• WebSockets o infraestructura serverless distribuida. |
| **Stretch (Solo si sobra tiempo)** | • Recorte asistido con **MobileSAM / EfficientSAM** para la caja manual.<br>• Manejo de **`stock > 1`** por artículo.<br>• Sugerencia automática de nombre/precio usando un VLM (ej. Gemini).<br>• Sonido de confirmación de venta en la pantalla del vendedor. |

---

## 5. Arquitectura del Sistema

Todo corre en **un solo servicio contenedorizado** para eliminar latencia de red interna, problemas de CORS y puntos de fallo entre servicios.

```mermaid
flowchart LR
  V["Vendedor (Web Móvil)"] -->|"Foto + precios"| API
  C["Comprador (Web Móvil)"] -->|"Selección + pago"| API
  subgraph API["FastAPI (Contenedor Único en Railway Hobby)"]
    UI["HTML / JS Estático + SVG + QR JS"]
    CV["Motor CV (ONNX Runtime CPU)"]
    DB[("SQLite WAL + Imágenes en Volumen")]
  end
  API -->|"POST /codi/qr o /codi/pn"| PEY["api.pey.mx"]
  PEY -->|"POST /webhooks/pey"| API
  C -.->|"Polling cada 2 s"| API
```

### Decisiones de Infraestructura
* **Despliegue obligatorio en Railway Hobby (\$5 USD/mes):** Soporta Docker, entrega HTTPS automático, cuenta con **volumen persistente** (hasta 5 GB) para SQLite y las fotos subidas, y es **always-on por defecto**. Se debe verificar explícitamente en ajustes que **App Sleeping / Serverless esté desactivado**.
* **Por qué descartar alternativas:**
  * *Railway Free / Trial:* **Sí duermen** tras 5–10 min de inactividad (App Sleeping) y limitan RAM/volumen (500 MB–1 GB RAM, 0.5 GB volumen).
  * *Vercel / Serverless:* No persiste SQLite ni archivos locales y sufre límites de tamaño/tiempo con modelos de visión.
  * *Hugging Face Spaces (Docker gratuito):* Se duerme tras inactividad; si llega un webhook mientras está dormido, el evento se pierde.
* **Permanencia y arranque:** El modelo ONNX se carga **una sola vez al iniciar la aplicación** (`lifespan` de FastAPI), con `uvicorn --workers 1` y endpoint `GET /health`. Mantener la demo activa al menos hasta el **19 de diciembre** (y recomendado hasta el **31 de enero de 2027** según `hackatonmexico.com`).

---

## 6. Pipeline de Visión por Computadora (CV)

> [!TIP]
> **Regla de oro de rendimiento:** La inferencia corre **únicamente una vez por puesto** cuando el vendedor sube la foto. Los compradores solo consumen polígonos ya guardados en JSON.

### Flujo de Inferencia
1. **Preprocesamiento obligatorio:** Aplicar `ImageOps.exif_transpose` (evita que fotos verticales de celular lleguen rotadas 90°) y redimensionar el lado mayor a **1280 px** (para guardar/mostrar; entrada fija `imgsz=640` al modelo).
2. **Detección automática:** **YOLO-World queda descartado** porque solo detecta cajas (no segmenta). El motor principal es **YOLO-seg** (nano/small) en ONNX (`imgsz=640` estático) con umbral de confianza bajo e **ignorando la clase**, ya que solo interesa la silueta del objeto. *(Opcional: probar **YOLOE-seg** solo si logra exportarse a ONNX y validarse en $\le 90$ minutos).*
3. **Limpieza geométrica:** Aplicar NMS y descartar máscaras diminutas (ruido) o gigantes (>60–70% de la imagen, que suelen corresponder a la mesa o mantel).
4. **Vectorización:** Simplificar contornos (`cv2.approxPolyDP`) y guardar vértices en **coordenadas normalizadas (`0.0` a `1.0`)**.
5. **Plan B sin latencia (Fallback en MVP):** **MobileSAM sale del MVP** para evitar dos modelos pesados en CPU y caching de embeddings. Si el modelo omite un objeto, el vendedor dibuja una caja manual y se guarda directamente como **polígono de 4 vértices**. *(SAM queda en Stretch).*
6. **Ejecución segura y tamaño real:** Correr la inferencia en threadpool con `asyncio.to_thread` y **`asyncio.Semaphore(1)`** para no bloquear el event loop (webhooks/polling) ni provocar OOM. Con `onnxruntime` + `opencv-python-headless` + `numpy` + pesos, la imagen Docker pesará **~450–650 MB**; medir RAM pico con `docker stats` antes de subir.

> [!NOTE]
> **Licencia de Ultralytics (AGPL-3.0):** Tanto `ultralytics` como sus pesos preentrenados estándar usan **AGPL-3.0**. Debes declararlo en *Componentes Previos* al entregar y, si operas o publicas el proyecto, hacerlo bajo términos compatibles con AGPL-3.0 (o usar pesos bajo licencia permisiva como Apache-2.0/MIT).

---

## 7. Modelo de Datos (SQLite)

Configuración obligatoria al abrir conexión: `PRAGMA journal_mode=WAL;`, `PRAGMA busy_timeout=5000;`, `PRAGMA foreign_keys=ON;` y servidor con `uvicorn --workers 1`.

| Tabla | Columnas Clave | Propósito / Notas |
| :--- | :--- | :--- |
| **`puestos`** | `id`, `nombre`, `imagen_path`, `edit_token`, `created_at` | `edit_token` protege la edición del puesto sin requerir login. |
| **`items`** | `id`, `puesto_id`, `nombre`, `precio_centavos`, `stock` (fijo `1` en MVP), `polygon_json`, `estado` (`disponible` \| `apartado` \| `vendido`), `apartado_hasta` | Almacena el polígono normalizado y el estado en vivo. Fijar `stock = 1` en MVP evita bloquear múltiples unidades con un solo apartado. |
| **`cobros`** | `id` (`INTEGER PRIMARY KEY AUTOINCREMENT`), `num_ref`, `pey_id`, `monto_visual_centavos`, `monto_cobrado_centavos`, `metodo` (`qr` \| `pn`), `estado` (`creando` \| `pendiente` \| `pagado` \| `expirado` \| `conflicto` \| `fallido`), `expira_en`, `created_at` | `id` autoincremental genera `num_ref` numérico (`str(id)`). En Modo Demo, `monto_cobrado_centavos = 1` (\$0.01). Se retira `transaction_id` de aquí para soportar múltiples pagos sobre un mismo QR. |
| **`cobro_items`** | `cobro_id`, `item_id`, `precio_centavos` | Permite cobrar 1 o varios artículos en un mismo QR/Push y liberar o marcar todos juntos. |
| **`pagos_webhook`** | `id`, `transaction_id` (`UNIQUE`), `webhook_id` (`UNIQUE`), `cobro_id`, `amount_centavos`, `date_paid`, `resultado` (`aplicado` \| `duplicado_qr` \| `tardio_conflicto` \| `monto_invalido`), `created_at` | Registra **cada** notificación de pago real aunque un mismo QR haya sido pagado dos veces, preservando trazabilidad para devoluciones manuales. |

---

## 8. Contrato de API y Flujo Transaccional de Cobro

### Endpoints (FastAPI)

| Método y Ruta | Acceso | Función |
| :--- | :--- | :--- |
| `POST /api/puestos` | Público | Sube la foto (máx. 10 MB), aplica EXIF/resize, corre YOLO-seg ONNX en `to_thread`, guarda puesto + items y devuelve `id` + `edit_token`. |
| `POST /api/puestos/{id}/items` | Requiere `edit_token` | Agrega un recorte manual guardando la caja `[x1, y1, x2, y2]` como polígono de 4 vértices. |
| `PUT /api/items/{id}` | Requiere `edit_token` | Actualiza `nombre`, `precio_centavos` o elimina/descarta un recorte falso. |
| `GET /api/puestos/{id}` | Público | Devuelve datos del puesto, URL de imagen, polígonos y estado actual (liberando apartados vencidos al consultar). |
| `POST /api/cobros` | Público | Recibe `item_ids[]`, `metodo` (`qr` o `pn`) y `telefono` (10 dígitos si es `pn`, sin persistir). Ejecuta el flujo transaccional de cobro. |
| `GET /api/cobros/{id}` | Público | Polling cada 2 s; si sigue `pendiente` tras $N$ segundos, dispara reconciliación activa contra Pey. |
| `GET /api/puestos/{id}/ventas` | Requiere `edit_token` | Lista de ventas confirmadas, montos y alertas de conflicto (`duplicado_qr` / `tardio_conflicto`) para el vendedor. |
| `POST /webhooks/pey` | Firma verificada | Lee body raw, verifica firma, valida `monto_cobrado_centavos` y registra en `pagos_webhook` con idempotencia. |
| `GET /health` | Público | Confirma que SQLite y el modelo ONNX están listos. |

### Flujo Transaccional de `POST /api/cobros` (Sin bloquear SQLite)
Nunca mantener una transacción abierta durante llamadas HTTP externas:
1. **`tx1` (`BEGIN IMMEDIATE`):** Liberar primero apartados vencidos de los ítems solicitados → ejecutar `UPDATE items SET estado='apartado', apartado_hasta=? WHERE id=? AND estado='disponible'` (validar `rowcount == 1` para cada ítem) → insertar fila en `cobros` en estado `creando` y sus `cobro_items` → `COMMIT`.
2. **Llamada HTTP externa:** Invocar `POST https://api.pey.mx/codi/qr` o `POST https://api.pey.mx/codi/pn` con timeout corto (ej. `10 s`), **fuera de la transacción**.
3. **`tx2` (`BEGIN IMMEDIATE`):**
   * Si Pey responde éxito (`201`/`200`): actualizar `cobros` a `pendiente` y guardar `pey_id` (`codiQrId` / ID push).
   * Si Pey falla o expira el timeout: revertir ítems a `disponible` (limpiando `apartado_hasta`) y marcar el cobro como `fallido`.

---

## 9. Integración con Pey (Seguridad, Campos y Reconciliación)

* **Credenciales:** `Authorization: Bearer <API_KEY>` y secreto del webhook únicamente en variables de entorno.
* **Endpoints confirmados y por validar:**
  * **QR:** `POST https://api.pey.mx/codi/qr` *(confirmado)*. No enviar `generateImage: true` para evitar latencia extra; el frontend dibuja el QR localmente desde `qrString` con una librería JS ligera.
  * **Push:** `POST https://api.pey.mx/codi/pn` *(ruta exacta según auditoría; confirmar con `curl`)* con `phoneNumber` (`string` de exactamente 10 dígitos sin `+52`, confirmado en `docs.pey.mx`).
* **Formato de campos:**
  * `numRef`: enviar `str(cobro.id)` (`string` que cumpla `^[0-9]{1,7}$`, confirmado como string en `docs.pey.mx`; regex según auditoría).
  * `concept`: máximo **40 caracteres**, texto ASCII limpio sin emojis para evitar rechazos bancarios.
  * `expiration`: **`600` segundos** (10 min); nunca menor a `360` s *(ejemplo `360` confirmado en `docs.pey.mx`; mínimo `360` s según auditoría)*.
  * **Montos:** Trabajar todo en **centavos enteros** en SQLite/backend y convertir al enviar a Pey; validar `0.01 <= monto <= 8000` (tope tradicional CoDi).
* **Emparejamiento vía `metadata` y eventos de webhook:**
  * Enviar `metadata: {"cobro_id": str(cobro.id)}` en el request y empatar en el webhook usando `metadata.externalMetadata.cobro_id`, con respaldo por `codiQrId` (para QR) y `numRef` *(estructura `metadata.externalMetadata` y eventos `codi.qr.payment_received` / `codi.pn.payment_received` según auditoría; confirmar con `curl` reales)*.
* **Verificación e idempotencia del webhook:**
  * Usar `standardwebhooks` sobre el **body RAW (`await request.body()`)** y los headers de la petición antes de parsear JSON.
  * Responder `200 OK` lo más rápido posible (<1–2 s).
  * Comparar `amount` del webhook contra **`cobros.monto_cobrado_centavos`** (no contra el precio visual en Modo Demo).
  * Si `transaction_id` ya existe en `pagos_webhook`, devolver `200 OK` sin efectos secundarios.
  * Si el cobro ya estaba `pagado` (segundo pago sobre el mismo QR) o `expirado`/ítems ya vendidos, registrar el pago en `pagos_webhook` como `duplicado_qr` o `tardio_conflicto` y notificar al vendedor en su panel.
* **Reconciliación activa (si se pierde un webhook):**
  * Para **QR:** consultar `GET /transaction/codi/qr/:id` *(según auditoría; confirmar con `curl`)*.
  * Para **Push:** no hay endpoint `GET` por ID de push documentado públicamente → consultar `GET /transaction/bank-account/:id` filtrando por `numRef` / `metadata` *(según auditoría; confirmar con `curl`)*.

---

## 10. Seguridad y Privacidad

* **Protección de uploads (`POST /api/puestos`):** Límite de archivo de **10 MB**, validación real de imagen con Pillow + `Image.MAX_IMAGE_PIXELS` (anti decompression-bomb) y **rate limit por IP** para proteger el volumen de 5 GB y la CPU.
* **Privacidad de teléfonos (regla del hackatón):** **Nunca persistir en SQLite ni imprimir en logs** el `phoneNumber` del comprador usado en CoDi Push.
* **Prevención de XSS:** Escapar o insertar vía `textContent` (nunca `innerHTML`) cualquier nombre de puesto o artículo al renderizar SVG, tooltips y listas.
* **Control de polling:** Detener el polling (`GET /api/cobros/{id}`) inmediatamente al llegar a un estado terminal (`pagado`, `expirado`, `conflicto`, `fallido`) y pausarlo cuando la pestaña esté oculta (`document.visibilityState === 'hidden'`).

---

## 11. Huecos, Riesgos y Mitigaciones (Revisión Crítica)

| # | Riesgo / Hueco | Por qué importa | Mitigación concreta | Severidad |
| :---: | :--- | :--- | :--- | :---: |
| **1** | **Un QR puede pagarse más de una vez antes de expirar** | Confirmado en `docs.pey.mx`. Dos pagos sobre un mismo QR llegan con distinto `transactionId`; un esquema 1:1 perdería el segundo pago. | Tabla `pagos_webhook` (`transaction_id UNIQUE`) + estado `duplicado_qr` y alerta al vendedor para devolución manual. | **Crítica** |
| **2** | **Destino del dinero multi-vendedor** | Una API Key de Pey apunta a una sola cuenta bancaria. | **MVP honesto:** 1 despliegue = 1 vendedor/puesto (en la demo corre sobre la cuenta de pruebas). Documentar soporte multi-tenant como roadmap. | **Alta** |
| **3** | **Validez oficial de la cuenta de pruebas en el hackatón** | Las reglas mencionan requisitos bancarios/fiscales en producción; no está explícito en texto público si la *testing bank account* basta para evaluar, ni está confirmado oficialmente que no reembolse. | **Pregunta abierta prioritaria** a organizadores en Discord/correo hoy; en Modo Demo usar \$0.01 MXN asumiendo que no hay reembolso automático. | **Alta** |
| **4** | **Webhook perdido o servidor caído** | Un fallo de red transitorio dejaría un cobro atascado en `pendiente`. | Reconciliación activa desde `GET /api/cobros/{id}`: `GET /transaction/codi/qr/:id` (QR) o `GET /transaction/bank-account/:id` (Push) *(confirmar endpoints con curl)*. | **Alta** |
| **5** | **Condición de carrera entre compradores** | Dos personas intentan apartar el mismo artículo al mismo tiempo. | `tx1 BEGIN IMMEDIATE` con `UPDATE ... WHERE id=? AND estado='disponible'` (`rowcount == 1`), liberando antes apartados vencidos, y HTTP fuera de la transacción. | **Alta** |
| **6** | **CV falla en objetos de bazar** | COCO solo cubre 80 clases; YOLO-World no segmenta. | YOLO-seg con confianza baja ignorando clase (opcional YOLOE-seg si sale en $\le 90$ min) + **caja manual de 4 vértices** (sin SAM en MVP) + **2 puestos de ejemplo**. | **Alta** |
| **7** | **Monto alterado, evento falso o fallo en Modo Demo** | Un POST falso o comparar \$0.01 del webhook contra el precio visual (\$250) rompería el cobro. | `standardwebhooks` sobre body raw + validar `amount == monto_cobrado_centavos`. | **Alta** |
| **8** | **Permanencia, requisitos fiscales y licencia AGPL-3.0** | Caída antes del 19 dic, falta de RFC/CURP/Constancia o no declarar pesos AGPL-3.0 puede invalidar elegibilidad/premio. | Railway **Hobby** sin App Sleeping hasta 19 dic (ideal 31 ene 2027); declarar Ultralytics AGPL-3.0 y componentes previos; tener RFC/Constancia listos. | **Alta** |
| **9** | **Expiración menor a 360 s o formato inválido de `numRef`/`concept`** | Pey rechazaría la creación del cobro (`expiration < 360`, `numRef` no string/largo, `concept > 40` o emojis). | `expiration = 600`, `numRef = str(cobro.id)`, `concept` truncado a $\le 40$ chars ASCII, `phoneNumber` validado a `^\d{10}$`. | **Media** |
| **10** | **Pago tardío tras expiración** | Alguien paga el QR vencido después de que otro compró el artículo. | Registrar en `pagos_webhook` como **`tardio_conflicto`** sin sobrescribir la venta ganadora; mostrar alerta para devolución manual (sin API de reembolsos). | **Media** |
| **11** | **Comprador en móvil no puede escanear su pantalla** | Desde su propio teléfono no puede apuntar la cámara a su pantalla. | Soportar **CoDi Push (`POST /codi/pn`)** además de QR *(confirmar con curl)*. | **Media** |
| **12** | **Abuso de uploads, XSS o spam de apartados** | Subidas masivas o apartados infinitos bloquean el puesto o llenan los 5 GB. | Upload máx. 10 MB + `MAX_IMAGE_PIXELS` + rate limit por IP + apartado 10 min + límite de apartados activos por IP + `textContent`. | **Media** |
| **13** | **Fotos rotadas, RAM de ONNX y bloqueo de event loop** | Imágenes EXIF rotadas o inferencia síncrona congelan webhooks y polling. | `exif_transpose` + resize 1280 px + `asyncio.to_thread` con `Semaphore(1)` + `uvicorn --workers 1`; medir RAM con `docker stats`. | **Media** |
| **14** | **Productos repetidos (`stock > 1`)** | En bazares puede haber 5 stickers idénticos bajo un recorte. | Diferido a Stretch (`stock = 1` fijo en MVP para evitar bloqueos cruzados). | **Baja** |

---

## 12. Decisiones por Confirmar Antes de Codificar

Confirma estos 5 puntos para congelar la implementación:

1. **Nombre del proyecto:** ¿`FotoPuesto`, `BazarSnap` u otro (sin `"pey"` ni `"CoDi"`)? *(Recomendado: `FotoPuesto`)*
2. **Carrito multi-objeto y `stock = 1` en MVP:** ¿Permitir seleccionar varios artículos en un cobro vía `cobro_items` pero fijando `stock = 1` por recorte? *(Recomendado: Sí)*
3. **Modelo CV y recorte manual:** ¿**YOLO-seg** agnóstico de clase en ONNX (`imgsz=640`) + caja manual guardada directamente como **4 vértices** (dejando **SAM fuera del MVP**)? *(Recomendado: Sí; probar YOLOE-seg solo si sale en $\le 90$ min)*
4. **Modo Demo (\$0.01 MXN):** ¿Mantener interruptor visible para cobrar \$0.01 reales validados contra `monto_cobrado_centavos`? *(Recomendado: Sí)*
5. **Hosting:** ¿Confirmamos **Railway Hobby (\$5 USD/mes)** con volumen persistente y App Sleeping desactivado? *(Recomendado: Sí)*

---

## 13. Mapeo con la Rúbrica del Jurado (`hackatonmexico.com`, Sección 11)

| Criterio | Peso Exacto | Cómo lo cubrimos |
| :--- | :---: | :--- |
| **Uso de CoDi y API de Pey** | **30%** | Integración productiva con QR + CoDi Push, webhooks firmados (`standardwebhooks`), `pagos_webhook` (idempotencia y doble pago), reconciliación y estado visual directo sobre la foto. |
| **Impacto / Relevancia** | **25%** | Ataca el comercio cotidiano en México (bazares universitarios, tianguis, emprendedores) eliminando el fraude por capturas falsas y comisiones de terminales. |
| **Originalidad** | **15%** | El catálogo entero nace de una sola foto y el polígono visual del objeto actúa como interfaz de cobro en tiempo real. |
| **Ejecución Técnica** | **15%** | YOLO-seg ONNX en CPU (`to_thread`), apartado atómico en SQLite (`WAL`), `tx1 → HTTP → tx2`, EXIF/seguridad y prevención de doble venta. |
| **Experiencia y Diseño** | **15%** | Cero fricción: publicar puesto en 30 s sin registros; pagar en 2 toques con QR o Push desde el mismo celular. |

---

## 14. Plan de Ejecución (Rumbo al 15 de Diciembre, 23:59 CDMX)

| Bloque de Tiempo | Objetivo Concreto | Criterio de Listo |
| :--- | :--- | :--- |
| **Paso 0 — Hoy primero (45 min)** | Validación real de Pey + pregunta a organizadores | Ejecutar **2 `curl` reales** (`POST /codi/qr` de \$0.01 con `expiration: 360` y `metadata`; `POST /codi/pn` a tu celular de 10 dígitos), inspeccionar payload real del webhook recibido y preguntar a organizadores si la cuenta de pruebas es válida para evaluar. |
| **Hoy en la noche (13 dic)** | Infraestructura + Esqueleto + Pago real mínimo | FastAPI desplegado en Railway Hobby (App Sleeping off, volumen + HTTPS); botón que genera QR de \$0.01; transferencia real verificada con `standardwebhooks` y guardada en `pagos_webhook`. |
| **Mañana temprano (14 dic)** | Visión por computadora lista y ligera | Pruebas locales con fotos tipo bazar; exportación de YOLO-seg a ONNX (`imgsz=640`); `POST /api/puestos` devolviendo polígonos normalizados + caja manual de 4 vértices; medir RAM con `docker stats`. |
| **Mañana en la tarde (14 dic)** | Experiencia completa vendedor + comprador | Vista comprador con `<svg>` clicable + QR JS, apartado atómico, cambio a **VENDIDO** en vivo, panel de ventas/conflictos del vendedor y reconciliación. |
| **15 de dic en la mañana** | Cierre, ejemplos, video y entrega | 2 puestos de ejemplo precargados, CoDi Push probado, instrucciones de prueba, video ($\le 3$ min) y entrega en `pey.build` **varias horas antes de las 23:59 CDMX**. |

---

## 15. Checklist Oficial de Entrega (`pey.build`)

* [ ] **Nombre y Descripción ($\le 500$ palabras):** Problema de bazares, solución en 1 foto y rol exacto de la API de Pey + webhooks (sin `"pey"` ni `"CoDi"` en el nombre).
* [ ] **Demo Pública (URL):** Enlace accesible en producción sin invitación ni login bloqueante (permanece en línea hasta el **19 de diciembre**, recomendado hasta **31 de enero de 2027**, sin cambios sustanciales post-cierre).
* [ ] **Video Demo ($\le 3$ min):** Enlace público (YouTube oculto o Loom) mostrando el flujo real desde el Mensaje de Cobro CoDi hasta la reacción en vivo.
* [ ] **Instrucciones de Prueba ($\le 1{,}000$ palabras):** Paso a paso para probar con puesto de ejemplo o foto propia en modo \$0.01 MXN.
* [ ] **Declaración de Componentes Previos y Terceros:** Listar pesos/librerías preentrenadas (incluyendo **Ultralytics AGPL-3.0**), `onnxruntime`, FastAPI, `standardwebhooks` y librería QR JS.
* [ ] **Lista Final de Integrantes:** Confirmar integrantes del equipo en el formulario del portal.
* [ ] **Repositorio GitHub (Opcional):** Enlace público o privado con acceso de lectura si decides incluirlo.

---

## 16. Guion Breve del Video Demo (Máx. 3:00 min)

* **0:00 – 0:30 | El problema:** En los bazares universitarios los vendedores no tienen terminal y sufren con capturas falsas de transferencias; además nadie quiere subir 20 productos uno por uno.
* **0:30 – 1:15 | Vista Vendedor (1 foto → puesto listo):** Subes una foto real de varios objetos sobre una mesa; el modelo segmenta en segundos, agregas un objeto faltante con caja manual, pones precios/nombres y publicas el link + QR.
* **1:15 – 2:25 | Vista Comprador + Pago Real CoDi:** Abres el link del puesto, tocas un artículo, generas el cobro de **\$0.01 MXN** vía CoDi (QR o Push), pagas desde la app real de tu banco en pantalla y el jurado ve en vivo cómo llega el webhook y el objeto se tacha como **VENDIDO**.
* **2:25 – 2:55 | Arquitectura y cierre:** Explicación breve (FastAPI + YOLO-seg ONNX + SQLite WAL + Standard Webhooks + `pagos_webhook` + apartado atómico) y por qué funciona en cualquier bazar de México sin comisiones.
