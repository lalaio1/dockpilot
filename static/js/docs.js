/* Inicialização local do Swagger UI (sem CDN e sem script inline). */
window.addEventListener("load", function () {
  if (!window.SwaggerUIBundle) return;
  window.ui = window.SwaggerUIBundle({
    url: "/api/openapi.json",
    dom_id: "#swagger-ui",
    deepLinking: true,
    presets: [
      window.SwaggerUIBundle.presets.apis,
      window.SwaggerUIStandalonePreset,
    ],
    plugins: [window.SwaggerUIBundle.plugins.DownloadUrl],
    layout: "StandaloneLayout",
  });
});
