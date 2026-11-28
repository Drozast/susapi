"use strict";
// Todo el texto se inserta con textContent: nada del servidor se interpreta como HTML.
(() => {
  const $ = (s) => document.querySelector(s);
  let csrf = "";
  let estado = null;

  function el(tag, props = {}, hijos = []) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "texto") e.textContent = v;
      else if (k === "clase") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else e.setAttribute(k, v);
    }
    for (const h of hijos) e.append(h);
    return e;
  }

  function aviso(msg) {
    const t = $("#toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(aviso.t);
    aviso.t = setTimeout(() => (t.hidden = true), 3500);
  }

  async function api(metodo, ruta, cuerpo) {
    const opts = { method: metodo, credentials: "same-origin", headers: {} };
    if (metodo !== "GET") {
      opts.headers["Content-Type"] = "application/json";
      opts.headers["X-CSRF"] = csrf;
      opts.body = JSON.stringify(cuerpo || {});
    }
    const r = await fetch("/panel/api/" + ruta, opts);
    const d = await r.json().catch(() => ({}));
    if (r.status === 401 && ruta !== "login") { mostrarLogin("Tu sesión se cerró. Vuelve a entrar."); throw new Error("sesión"); }
    if (!r.ok) throw new Error(d.error || "error " + r.status);
    return d;
  }

  function mostrarLogin(msg) {
    csrf = ""; estado = null;
    $("#vista-panel").hidden = true;
    $("#vista-login").hidden = false;
    $("#error-login").textContent = msg || "";
    $("#form-login").reset();
    $("#clave-nueva").hidden = true;
  }

  function pintar(d) {
    estado = d; csrf = d.csrf;
    $("#vista-login").hidden = true;
    $("#vista-panel").hidden = false;
    $("#nombre-api").textContent = d.nombre;
    document.title = d.nombre + " · panel";
    const n = (x) => (x || 0).toLocaleString("es-CL");

    $("#tabla-agentes").replaceChildren(...(d.agentes.length ? d.agentes.map((a) => el("tr", {}, [
      el("td", { texto: a.nombre }),
      el("td", { clase: "num", texto: n(a.peticiones) }),
      el("td", { clase: "num", texto: n(a.errores) }),
      el("td", { clase: "num", texto: n(a.entrada) }),
      el("td", { clase: "num", texto: n(a.salida) }),
      el("td", {}, [el("button", { clase: "peligro", type: "button", texto: "Revocar", onclick: () => revocar(a.nombre) })]),
    ])) : [el("tr", {}, [el("td", { colspan: "6", clase: "sub", texto: "Aún no hay agentes. Crea el primero abajo." })])]));

    const opcionesEsfuerzo = (sel) => d.esfuerzos.map((e) => el("option", e === sel ? { value: e, selected: "" } : { value: e }, [e]));
    $("#esfuerzo-nuevo").replaceChildren(...opcionesEsfuerzo("medium"));

    $("#tabla-perfiles").replaceChildren(...Object.entries(d.perfiles).map(([nombre, p]) => {
      const modelo = el("input", { value: p.modelo, list: "modelos", maxlength: "64", "aria-label": "modelo de " + nombre });
      const esfuerzo = el("select", { "aria-label": "esfuerzo de " + nombre }, opcionesEsfuerzo(p.esfuerzo));
      const defecto = el("input", { type: "radio", name: "defecto", "aria-label": "por defecto " + nombre, onchange: () => porDefecto(nombre) });
      defecto.checked = nombre === d.perfil_por_defecto;
      return el("tr", {}, [
        el("td", { texto: nombre }),
        el("td", {}, [modelo]),
        el("td", {}, [esfuerzo]),
        el("td", {}, [defecto]),
        el("td", {}, [
          el("button", { clase: "secundario", type: "button", texto: "Guardar", onclick: () => guardarPerfil(nombre, modelo.value, esfuerzo.value) }), " ",
          el("button", { clase: "peligro", type: "button", texto: "Borrar", onclick: () => borrarPerfil(nombre) }),
        ]),
      ]);
    }));

    const previo = $("#perfil-prueba").value;
    $("#perfil-prueba").replaceChildren(...Object.keys(d.perfiles).map((p) => el("option", { value: p }, [p])));
    $("#perfil-prueba").value = d.perfiles[previo] ? previo : d.perfil_por_defecto;

    const c = d.cuenta_conectada;
    $("#cuenta-on").hidden = !c;
    $("#cuenta-off").hidden = !!c;
    if (c) {
      $("#cuenta-etiqueta").textContent = c.etiqueta ? ": " + c.etiqueta : "";
      $("#cuenta-desde").textContent = c.desde ? "Desde el " + new Date(c.desde).toLocaleString("es-CL") : "";
      $("#form-reconectar").hidden = true;
      $("#form-codigo-auth").hidden = true;
    }

    ejemplos();

    $("#tabla-actividad").replaceChildren(...(d.ultimas.length ? d.ultimas.map((u) => el("tr", {}, [
      el("td", { texto: (u.t || "").replace("T", " ").replace("+00:00", "") }),
      el("td", { texto: u.agente || "" }),
      el("td", { texto: u.perfil || "—" }),
      el("td", { texto: u.modelo || "—" }),
      el("td", { texto: u.esfuerzo || "—" }),
      el("td", { clase: "num", texto: u.ok ? n(u.entrada) + " / " + n(u.salida) : "—" }),
      el("td", { clase: "num", texto: n(u.ms) }),
      el("td", { clase: u.ok ? "estado-ok" : "estado-error", texto: u.ok ? "ok" : (u.error || "error") }),
    ])) : [el("tr", {}, [el("td", { colspan: "8", clase: "sub", texto: "Sin actividad todavía." })])]));
  }

  // ---- Cómo conectar: ejemplos con la dirección real y, si recién creaste una, la clave real
  let claveEjemplo = "", ejemplo = "curl";
  function ejemplos() {
    const base = location.origin, ruta = (estado && estado.ruta) || "/api";
    const perfil = (estado && estado.perfil_por_defecto) || "normal";
    const clave = claveEjemplo || "TU-CLAVE";
    const textos = {
      curl: `curl ${base}${ruta}/chat \\
  -H "Authorization: Bearer ${clave}" \\
  -d '{"perfil":"${perfil}","mensajes":[{"rol":"usuario","texto":"Hola, ¿funcionas?"}]}'

# Respuesta: {"texto": "…", "perfil": "${perfil}", "tokens": {…}, "ms": …}
# Con "stream": true recibes la respuesta por partes.`,
      python: `# pip install openai
from openai import OpenAI

ia = OpenAI(base_url="${base}/v1", api_key="${clave}")

r = ia.chat.completions.create(
    model="${perfil}",              # tu perfil
    # reasoning_effort="high",      # opcional
    messages=[
        {"role": "system", "content": "Eres un asistente útil."},
        {"role": "user", "content": "Hola, ¿funcionas?"},
    ],
)
print(r.choices[0].message.content)`,
      js: `const r = await fetch("${base}${ruta}/chat", {
  method: "POST",
  headers: { "Authorization": "Bearer ${clave}", "Content-Type": "application/json" },
  body: JSON.stringify({
    perfil: "${perfil}",
    mensajes: [{ rol: "usuario", texto: "Hola, ¿funcionas?" }],
  }),
});
const { texto } = await r.json();
console.log(texto);`,
      herramientas: `Elige el proveedor «OpenAI» u «OpenAI compatible» y llena:

  Base URL : ${base}/v1
  API Key  : ${clave}
  Model    : ${perfil}

n8n      → Credenciales → OpenAI → Base URL y API Key. En el nodo de chat, Model = ${perfil}
opencode → proveedor compatible con OpenAI con esa Base URL; modelo = ${perfil}
Open WebUI, Continue, LangChain, LlamaIndex → igual: Base URL + API Key + Model`,
    };
    $("#ejemplo-codigo").textContent = textos[ejemplo];
    $("#ejemplo-nota").textContent = claveEjemplo
      ? "Los ejemplos ya traen la clave que acabas de crear. Al recargar la página dejará de verse."
      : "Crea un agente arriba y los ejemplos se rellenan con su clave.";
    $("#dato-url-openai").textContent = base + "/v1";
    $("#dato-url-propia").textContent = base + ruta + "/chat";
    $("#dato-perfiles").textContent = estado ? Object.keys(estado.perfiles).join(" · ") : "";
    if (claveEjemplo) $("#dato-clave").textContent = claveEjemplo;
  }
  document.querySelectorAll(".pestana").forEach((b) => b.addEventListener("click", () => {
    document.querySelectorAll(".pestana").forEach((x) => x.classList.toggle("activa", x === b));
    ejemplo = b.dataset.ej;
    ejemplos();
  }));
  document.querySelectorAll(".copiar").forEach((b) => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#" + b.dataset.de).textContent); aviso("Copiado"); } catch { aviso("Cópialo a mano"); }
  }));

  async function cargar() {
    try { pintar(await api("GET", "estado")); } catch (e) { if (e.message !== "sesión") mostrarLogin(); }
  }

  async function revocar(nombre) {
    if (!confirm("¿Revocar la clave de «" + nombre + "»? Ese agente dejará de funcionar de inmediato.")) return;
    try { pintar(await api("DELETE", "agentes/" + encodeURIComponent(nombre))); aviso("Clave revocada"); } catch (e) { aviso(e.message); }
  }
  async function guardarPerfil(nombre, modelo, esfuerzo) {
    try { pintar(await api("PUT", "perfiles/" + encodeURIComponent(nombre), { modelo, esfuerzo })); aviso("Perfil guardado"); } catch (e) { aviso(e.message); }
  }
  async function borrarPerfil(nombre) {
    if (!confirm("¿Borrar el perfil «" + nombre + "»? Los agentes que lo usen recibirán error.")) return;
    try { pintar(await api("DELETE", "perfiles/" + encodeURIComponent(nombre))); aviso("Perfil borrado"); } catch (e) { aviso(e.message); }
  }
  async function porDefecto(nombre) {
    try { pintar(await api("POST", "por-defecto", { perfil: nombre })); aviso("Perfil por defecto: " + nombre); } catch (e) { aviso(e.message); cargar(); }
  }

  function enviar(form, fn) {
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const boton = form.querySelector("button[type=submit]");
      boton.disabled = true;
      try { await fn(Object.fromEntries(new FormData(form))); } finally { boton.disabled = false; }
    });
  }

  enviar($("#form-login"), async (d) => {
    try {
      const r = await api("POST", "login", d);
      csrf = r.csrf;
      await cargar();
    } catch (e) { $("#error-login").textContent = e.message; $("#form-login [name=codigo]").value = ""; }
  });

  enviar($("#form-agente"), async (d) => {
    try {
      const r = await api("POST", "agentes", d);
      pintar(r.estado);
      $("#clave-texto").textContent = r.clave;
      claveEjemplo = r.clave;
      ejemplos();
      $("#clave-nueva").hidden = false;
      $("#form-agente").reset();
    } catch (e) { aviso(e.message); }
  });

  enviar($("#form-perfil"), async (d) => {
    try { pintar(await api("PUT", "perfiles/" + encodeURIComponent(d.nombre), d)); $("#form-perfil").reset(); aviso("Perfil agregado"); } catch (e) { aviso(e.message); }
  });

  enviar($("#form-clave"), async (d) => {
    try { await api("POST", "clave", d); $("#form-clave").reset(); aviso("Contraseña cambiada. Se cerraron las otras sesiones."); } catch (e) { aviso(e.message); }
  });

  function pasosCuenta(paso) {
    $("#form-reconectar").hidden = paso !== 1;
    $("#form-codigo-auth").hidden = paso !== 2;
    $("#cuenta-off").hidden = paso !== 0 || !!(estado && estado.cuenta_conectada);
  }

  $("#cuenta-entrar").addEventListener("click", () => { pasosCuenta(1); $("#form-reconectar [name=actual]").focus(); });
  document.querySelectorAll("form.pasos .cancelar").forEach((b) => b.addEventListener("click", () => {
    $("#form-reconectar").reset(); $("#form-codigo-auth").reset(); pasosCuenta(0);
  }));

  $("#cuenta-salir").addEventListener("click", async () => {
    if (!confirm("¿Cerrar la sesión de esta cuenta de Claude?\n\nTus agentes y sus claves no cambian, pero no podrán responder hasta que inicies sesión con una cuenta.")) return;
    try { pintar(await api("POST", "cuenta/salir")); aviso("Sesión de la cuenta cerrada"); } catch (e) { aviso(e.message); }
  });

  enviar($("#form-reconectar"), async (d) => {
    try {
      aviso("Preparando el login… puede tardar unos segundos");
      const r = await api("POST", "cuenta/iniciar", { actual: d.actual, codigo: d.codigo, etiqueta: d.nombre_cuenta });
      if (!/^https:\/\/claude\.ai\/oauth\/authorize\?/.test(r.url)) throw new Error("enlace inesperado");
      $("#enlace-auth").href = r.url;
      $("#form-reconectar").reset();
      pasosCuenta(2);
    } catch (e) { aviso(e.message); $("#form-reconectar [name=codigo]").value = ""; }
  });

  enviar($("#form-codigo-auth"), async (d) => {
    try {
      aviso("Conectando…");
      pintar(await api("POST", "cuenta/codigo", d));
      $("#form-codigo-auth").reset();
      aviso("Sesión iniciada. Usa «Probar» para verificarla.");
    } catch (e) { aviso(e.message); }
  });

  $("#copiar").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#clave-texto").textContent); aviso("Copiada"); } catch { aviso("Cópiala a mano"); }
  });

  $("#probar").addEventListener("click", async (ev) => {
    const b = ev.currentTarget; b.disabled = true;
    $("#resultado-prueba").textContent = "Enviando…";
    try {
      const r = await api("POST", "probar", { perfil: $("#perfil-prueba").value });
      $("#resultado-prueba").textContent = (r.ok ? "Respondió: " : "Error: ") + r.texto + " · " + r.ms + " ms";
      cargar();
    } catch (e) { $("#resultado-prueba").textContent = e.message; } finally { b.disabled = false; }
  });

  $("#salir").addEventListener("click", async () => {
    try { await api("POST", "salir"); } catch {}
    mostrarLogin("Sesión cerrada.");
  });

  cargar();
})();
