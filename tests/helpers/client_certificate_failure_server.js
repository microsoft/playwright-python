// Copyright (c) Microsoft Corporation.
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
// http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

// Servers from CC-044, CC-045 and CC-046 in tests/library/client-certificates.spec.ts.
const fs = require('fs');
const path = require('path');
const https = require('https');
const http2 = require('http2');
const tls = require('tls');

const [kind, requestCert] = process.argv.slice(2);
const asset = name => path.join(__dirname, '../assets/client-certificates/server', name);
const options = {
  key: fs.readFileSync(asset('server_key.pem')),
  cert: fs.readFileSync(asset('server_cert.pem')),
  requestCert: requestCert === 'true',
  rejectUnauthorized: false,
};
const sockets = new Set();
let server;
if (kind === 'before-response') {
  server = tls.createServer({ ...options, ALPNProtocols: ['h2'] }, socket => {
    socket.on('error', () => {});
    // The server gets the first bytes of the browser and resets without an answer.
    socket.once('data', () => {
      for (const socket of sockets)
        socket.resetAndDestroy();
    });
  });
} else if (kind === 'reset' || kind === 'corrupt') {
  options.ca = [fs.readFileSync(asset('server_cert.pem'))];
  server = (kind === 'reset' ? http2.createSecureServer : https.createServer)(options, (req, res) => {
    if (req.url === '/reset') {
      for (const socket of sockets)
        socket.resetAndDestroy();
      return;
    }
    if (req.url === '/corrupt') {
      res.writeHead(200, { 'Content-Type': 'text/plain' });
      res.write('start', () => {
        for (const socket of sockets)
          socket.write('This is not a TLS record.');
      });
      return;
    }
    res.writeHead(200, { 'Content-Type': 'text/html' });
    res.end('<title>Ready</title>');
  });
} else {
  throw new Error(`Unknown client certificate failure server: ${kind}`);
}
server.on('connection', socket => sockets.add(socket));
server.listen(0, '127.0.0.1', () => console.log(`Listening on ${server.address().port}`));
process.on('SIGINT', () => {
  for (const socket of sockets)
    socket.destroy();
  server.close(() => process.exit(0));
});
