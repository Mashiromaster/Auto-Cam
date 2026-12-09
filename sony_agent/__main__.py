import argparse
import ipaddress
import os

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description='Sony Cam Agent 本地摄影工作台')
    parser.add_argument('--port', type=int, default=int(os.environ.get('SONY_AGENT_PORT', '8765')))
    parser.add_argument('--host', default=os.environ.get('SONY_AGENT_HOST', '127.0.0.1'))
    parser.add_argument('--allowed-host', action='append', default=[],
                        help='额外允许访问的 Host 名称或 IP，可重复传入')
    parser.add_argument('--ssl-certfile', default=os.environ.get('SONY_AGENT_SSL_CERTFILE'))
    parser.add_argument('--ssl-keyfile', default=os.environ.get('SONY_AGENT_SSL_KEYFILE'))
    parser.add_argument('--demo', action='store_true', help='显式启用演示相机；不执行真机操作')
    args = parser.parse_args()
    try:
        is_loopback = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        is_loopback = args.host.lower() == 'localhost'
    if not is_loopback and (not args.ssl_certfile or not args.ssl_keyfile):
        parser.error('局域网摄像头访问必须使用 HTTPS，请同时配置 --ssl-certfile 与 --ssl-keyfile。')
    if not is_loopback and not args.allowed_host and not os.environ.get('SONY_AGENT_ALLOWED_HOSTS'):
        parser.error('局域网访问必须通过 --allowed-host 明确允许工作台访问地址。')
    if any('*' in host for host in args.allowed_host) or '*' in os.environ.get('SONY_AGENT_ALLOWED_HOSTS', ''):
        parser.error('为避免 DNS rebinding，允许访问的 Host 必须是精确主机名或 IP，不支持通配符。')
    scheme = 'https' if args.ssl_certfile and args.ssl_keyfile else 'http'
    print(f'Sony Cam Agent: {scheme}://{args.host}:{args.port}', flush=True)
    uvicorn.run(
        create_app(backend='demo' if args.demo else None, port=args.port, allowed_hosts=args.allowed_host),
        host=args.host, port=args.port, log_level='info',
        ssl_certfile=args.ssl_certfile, ssl_keyfile=args.ssl_keyfile,
        ws_max_size=2_000_000, ws_max_queue=1,
    )


if __name__ == '__main__':
    main()
