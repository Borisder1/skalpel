"""Optional external TradingView MCP validation. No imports from the bot."""
import argparse
import asyncio
import json
import os
from pathlib import Path

ALLOWED = ('validate_pine_script','get_pine_script_info','run_pine_indicator','run_pine_backtest')


def arguments(tool,source,options):
    if tool.name not in ALLOWED:
        raise ValueError('unsupported tool')
    props = tool.inputSchema['properties']
    keys = [k for k in ('source','code','script','source_code','pine_script','sourceCode','script_source')
            if k in props and props[k].get('type')=='string']
    if len(keys)!=1 or keys[0] in options or set(options)-props.keys():
        raise ValueError('check published input schema')
    args = dict(options,**{keys[0]:source})
    if set(tool.inputSchema.get('required',[]))-args.keys():
        raise ValueError('missing tool arguments')
    return args


async def run(session,file,method,options):
    await session.initialize()
    tools = {t.name:t for t in (await session.list_tools()).tools if t.name in ALLOWED}
    if not method:
        return {k:v.inputSchema for k,v in tools.items()}
    if method not in tools:
        raise ValueError('TradingView capability unavailable')
    params = arguments(tools[method],file.read_text(),options)
    response = await session.call_tool(method,arguments=params)
    if response.isError:
        raise ValueError('TradingView tool returned an error')
    return response.model_dump(mode='json')


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',type=Path,nargs='?',default=Path('BTC35.pine'))
    parser.add_argument('--method',choices=ALLOWED)
    parser.add_argument('--options',type=json.loads,default={})
    args = parser.parse_args()
    token = os.environ.get('TV_OAUTH_ACCESS_TOKEN')
    if not token:
        parser.error('requires an authenticated TradingView OAuth session')
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client('https://mcp.tradingview.com/mcp',
            headers={'Authorization':'Bearer '+token}) as (rx,tx,_):
        async with ClientSession(rx,tx) as session:
            print(json.dumps(await run(session,args.file,args.method,args.options),ensure_ascii=False))


if __name__=='__main__':
    asyncio.run(main())
