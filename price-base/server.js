// Минимальный статический сервер для price-base.
// Принимает --host/--port (и позиционный порт) — Kimi Work пробрасывает свои.
const http = require("http");
const fs = require("fs");
const path = require("path");

const args = process.argv.slice(2);
function arg(name, dflt) {
  const i = args.findIndex(a => a === name || a.startsWith(name + "="));
  if (i === -1) return dflt;
  return args[i].includes("=") ? args[i].split("=")[1] : args[i + 1];
}
const HOST = arg("--host", "127.0.0.1");
const PORT = +arg("--port", args.find(a => /^\d+$/.test(a)) || 7100);

const MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript",
              ".json": "application/json; charset=utf-8", ".css": "text/css",
              ".png": "image/png", ".svg": "image/svg+xml"};

http.createServer((req, res) => {
  let p = decodeURIComponent(req.url.split("?")[0]);
  if (p === "/") p = "/index.html";
  const file = path.join(__dirname, path.normalize(p));
  if (!file.startsWith(__dirname)) { res.writeHead(403); return res.end(); }
  fs.readFile(file, (err, data) => {
    if (err) { res.writeHead(404); return res.end("404"); }
    res.writeHead(200, {"Content-Type": MIME[path.extname(file)] || "application/octet-stream"});
    res.end(data);
  });
}).listen(PORT, HOST, () => console.log(`price-base: http://${HOST}:${PORT}/`));
