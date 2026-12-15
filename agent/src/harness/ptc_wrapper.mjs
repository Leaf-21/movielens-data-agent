// 迭代四 PTC TypeScript 受控执行包装器（成员C）
// 由 Python PTC runner 启动：
//   node --permission --allow-fs-read=<sandbox> --allow-fs-read=<harness_dir>
//        ptc_wrapper.mjs <sandbox>/program.ts
// 程序只能通过全局异步函数 invokeTool(toolName, input) 调用白名单业务工具；
// 所有工具实际执行与轨迹记录都在 Python HarnessAdapter 中完成。
import { pathToFileURL } from 'node:url';

let nextCallId = 0;
const pending = new Map();
const lineQueue = [];
let lineWaiter = null;
let inputBuf = '';

function send(msg) {
  process.stdout.write(JSON.stringify(msg) + '\n');
}

function finish(code, msg) {
  const text = JSON.stringify(msg) + '\n';
  process.stdout.write(text, () => {
    try {
      process.stdin.pause();
      process.stdin.destroy();
    } catch (_) {
      // ignore
    }
    process.exit(code);
  });
}

function handleLine(line) {
  if (!line) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch (_) {
    return;
  }
  if (msg && msg.type === 'tool_result') {
    const waiter = pending.get(msg.call_id);
    if (waiter) {
      pending.delete(msg.call_id);
      if (msg.error) {
        waiter.reject(new Error(String(msg.error)));
      } else {
        waiter.resolve(msg.result);
      }
    }
  }
}

process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => {
  inputBuf += chunk;
  let idx;
  while ((idx = inputBuf.indexOf('\n')) >= 0) {
    const line = inputBuf.slice(0, idx);
    inputBuf = inputBuf.slice(idx + 1);
    handleLine(line);
  }
});
process.stdin.on('end', () => {
  inputBuf = '';
});

function invokeTool(toolName, input) {
  const callId = ++nextCallId;
  return new Promise((resolve, reject) => {
    pending.set(callId, { resolve, reject });
    send({
      type: 'tool_call',
      call_id: callId,
      tool_name: toolName,
      input: input,
    });
  });
}

globalThis.invokeTool = invokeTool;

const logs = [];
function stringifyArg(a) {
  if (typeof a === 'string') return a;
  try {
    return JSON.stringify(a);
  } catch (_) {
    return String(a);
  }
}

for (const level of ['log', 'info', 'warn', 'error', 'debug']) {
  console[level] = (...args) => {
    const text = args.map(stringifyArg).join(' ');
    logs.push({ level, text });
    send({ type: 'log', level, text });
  };
}

async function main() {
  const programPath = process.argv[2];
  if (!programPath) {
    finish(2, { type: 'error', message: 'missing program path', logs });
    return;
  }
  send({ type: 'ready' });
  try {
    const ns = await import(pathToFileURL(programPath).href);
    // 若程序没有 await 未完成调用，等待所有未完成的 invokeTool 调用返回
    while (pending.size > 0) {
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    let result = null;
    if (ns && Object.prototype.hasOwnProperty.call(ns, 'default')) {
      result = ns.default;
      if (result && typeof result.then === 'function') {
        result = await result;
      }
    }
    finish(0, { type: 'done', result: result === undefined ? null : result, logs });
  } catch (err) {
    const message = (err && err.stack) ? String(err.stack) : String(err);
    finish(1, { type: 'error', message, logs });
  }
}

main();
