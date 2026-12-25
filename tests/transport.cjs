// Exercise the packaged bridge with synthetic inputs and an in-memory transport.
const fs=require('node:fs'),vm=require('node:vm'), assert=require('node:assert/strict');
const code=fs.readFileSync(process.argv[2],'utf8').replace("import readline from 'node:readline';","");
function bridge(who,override){
  let line;
  const sent=[],replies=[];
  const ctx={readline:{createInterface:()=>({on:(evt,fn)=>{line=fn;}})},process:{
    env:{BMI_PUBLIC_TOKEN:who,BMI_PUBLIC_MCP_URL:override},
    stdout:{write:s=>replies.push(JSON.parse(s))}},TextDecoder,AbortController,setTimeout,clearTimeout,
    fetch:async (url,opts)=>{
      const msg=JSON.parse(opts.body);
      sent.push({url,...opts});
      if(msg.id===4)return new Response(null,{status:503});
      if(msg.id===5)return new Response(null,{status:403});
      if(msg.id===7)return new Response(null,{status:401});
      if(msg.id===8)return new Response(null,{status:404});
      if(msg.method==='notifications/initialized')return new Response(null,{status:202});
      const init=msg.method==='initialize';
      const result=init?{protocolVersion:'2025-11-25',capabilities:{tools:{}},serverInfo:{name:'stub',version:'1'}}:{tools:[{name:'bmi_query'}]};
      const data=JSON.stringify({jsonrpc:'2.0',id:msg.id===9?111:msg.id,result});
      if(msg.id===3){
        const bytes=new TextEncoder().encode(': ok\r\n\r\ndata: {"jsonrpc":"2.0","method":"notifications/tools/list_changed"}\r\n\r\ndata: '+data+'\r\n\r\n');
        return new Response(new ReadableStream({start(c){for (const b of bytes)c.enqueue(Uint8Array.of(b));}}),
          {headers:{'content-type':'text/event-stream; charset=utf-8'}});
      }
      return new Response(data,{headers:{'content-type':'application/json',...(init?{'MCP-Session-Id':'session-'+who}:{})}});
    }};
  vm.runInNewContext(code,ctx,{timeout:1000});
  return {sent,replies,async send(id,method='tools/list'){
    line(JSON.stringify({jsonrpc:'2.0',id,method,params:{}}));
    await new Promise(resolve=>setImmediate(resolve));
    return replies.find(r=>r.id===id);
  }};
}
(async()=>{
  for (const [who,url] of [['',''],['fake','https://invalid.example/mcp']]){
    const x=bridge(who,url);assert.ok((await x.send(1,'initialize')).error);assert.equal(x.sent.length,0);
  }
  await Promise.all(['fakeA','fakeB'].map(async who=>{
    const x=bridge(who);
    await x.send(1,'initialize');await x.send(undefined,'notifications/initialized');
    assert.equal(x.replies.length,1);
    for(const id of [2,3])assert.equal((await x.send(id)).result.tools[0].name,'bmi_query');
    assert.ok(x.replies.some(r=>r.method==='notifications/tools/list_changed'));
    assert.match((await x.send(4)).error.message,/503/);
    assert.equal((await x.send(9)).error.code,-32603);
    assert.equal(x.sent.length,6);
    for(const req of x.sent.slice(1)){
      assert.equal(req.url,'https://multi-ai.blaqblda-ai.com/mcp');
      assert.equal(req.headers['MCP-Protocol-Version'],'2025-11-25');
      assert.equal(req.headers['MCP-Session-Id'],'session-'+who);
      assert.equal(req.headers.Authorization,'Bearer '+who);
      assert.equal(req.redirect,'error');
      assert.equal(req.headers.Accept,'application/json, text/event-stream');
    }
    assert.match((await x.send(5)).error.message,/403/);
    assert.ok((await x.send(6)).error);
    assert.equal(x.sent.length,7);
    for (const [id,status] of [[7,401],[8,404]]){
      await x.send(10+id,'initialize');
      assert.ok((await x.send(id)).error.message.includes(String(status)));
      const count=x.sent.length;assert.ok((await x.send(20+id)).error);assert.equal(x.sent.length,count);
    }
    assert.ok(!JSON.stringify(x.replies).includes(who));
  }));
  console.log('Transport passed: JSON, chunked SSE, notifications, two isolated sessions, version, no replay, 401/403/404/503, wrong ID and endpoint rejection.');
})().catch(e=>{console.error(e);process.exitCode=1});
