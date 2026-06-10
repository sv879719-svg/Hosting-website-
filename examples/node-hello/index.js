// Minimal Node web app for the sandbox platform.
// Listens on the port provided in the PORT environment variable (default 8080).
const http = require("http");

const PORT = process.env.PORT || 8080;

const server = http.createServer((req, res) => {
  console.log("request:", req.url);
  res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
  res.end(
    "<h1>Hello from a sandboxed Node app!</h1>" +
    "<p>Running inside an isolated Docker container.</p>"
  );
});

server.listen(PORT, "0.0.0.0", () => {
  console.log(`Node app listening on :${PORT}`);
});
