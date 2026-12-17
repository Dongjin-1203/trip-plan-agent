import { BlockList, isIP } from "node:net";

// 인터넷에서 온 접속자의 주소일 수 없는 대역(사설·루프백·링크 로컬 등)
const internal = new BlockList();
for (const [net, prefix] of [
  ["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8],
  ["169.254.0.0", 16], ["172.16.0.0", 12], ["192.168.0.0", 16],
] as const) internal.addSubnet(net, prefix, "ipv4");
for (const [net, prefix] of [["::", 127], ["fc00::", 7], ["fe80::", 10]] as const) internal.addSubnet(net, prefix, "ipv6");

/**
 * X-Forwarded-For에서 접속자의 원본 IP를 꺼낸다. 확인할 수 없으면 null.
 * Cloud Run은 실제 접속자 IP를 목록의 "맨 끝"에 붙인다. 앞쪽 값은 접속자가 임의로 보낼 수 있어 쓰지 않는다.
 * 이 헤더가 없으면 Next.js가 연결 상대(앞단 프록시)의 내부 주소를 대신 채우므로, 공개 주소가 아니면 원본으로 보지 않는다.
 */
export function originIp(xff: string | null): string | null {
  const ip = (xff?.split(",").pop() ?? "").trim().replace(/^::ffff:(?=\d+\.)/i, "");
  const version = isIP(ip);
  if (!version || internal.check(ip, version === 6 ? "ipv6" : "ipv4")) return null;
  return ip;
}
