// Unit tests for the fetch_url tool caps (size / timeout / protocol).
//
// Run:  node test/fetch_url.test.mjs
import http from "node:http";
import assert from "node:assert";
import { fetchWithCaps, MAX_BODY_BYTES } from "../tools/fetch_url.js";

async function main() {
  // invalid url -> error text, ok:false
  let r = await fetchWithCaps("not a url");
  assert.strictEqual(r.ok, false);
  assert.match(r.text, /invalid url/i);

  // unsupported protocol -> error text
  r = await fetchWithCaps("file:///etc/passwd");
  assert.strictEqual(r.ok, false);
  assert.match(r.text, /unsupported protocol/i);

  // simple local server returning text
  const server = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end("hello from capture test server");
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;

  r = await fetchWithCaps(`http://127.0.0.1:${port}/ok`);
  assert.strictEqual(r.ok, true);
  assert.match(r.text, /hello from capture test server/);

  // html page -> stripped to text
  const htmlServer = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/html" });
    res.end("<html><head><style>a{}</style><script>var x=1;</script></head><body><h1>Title</h1><p>Some <b>body</b> text.</p></body></html>");
  });
  await new Promise((resolve) => htmlServer.listen(0, "127.0.0.1", resolve));
  const htmlPort = htmlServer.address().port;
  r = await fetchWithCaps(`http://127.0.0.1:${htmlPort}/page`);
  assert.strictEqual(r.ok, true);
  assert.match(r.text, /Title/);
  assert.match(r.text, /body text/);
  assert.doesNotMatch(r.text, /<script/);

  // body cap -> too-large error
  const bigServer = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/plain" });
    const big = "x".repeat(MAX_BODY_BYTES + 100 * 1024);
    res.write(big.slice(0, 4096));
    // keep the body open long enough to exceed the cap
    const interval = setInterval(() => {
      try {
        res.write(big.slice(0, 16384));
      } catch {
        clearInterval(interval);
      }
    }, 5);
    req.on("close", () => clearInterval(interval));
  });
  await new Promise((resolve) => bigServer.listen(0, "127.0.0.1", resolve));
  const bigPort = bigServer.address().port;
  r = await fetchWithCaps(`http://127.0.0.1:${bigPort}/big`);
  assert.strictEqual(r.ok, false);
  assert.match(r.text, /cap|too large/i);

  server.close();
  htmlServer.close();
  bigServer.close();
  console.log("fetch_url caps: PASS (invalid url, protocol, plain text, html strip, body cap)");
}

main().then(() => process.exit(0)).catch((e) => {
  console.error("fetch_url caps: FAIL", e);
  process.exit(1);
});
