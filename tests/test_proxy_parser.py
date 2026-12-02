import json
import random
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import quote, unquote, urlsplit

from proxy_parser import (
    ProxyParseError,
    load_domains,
    load_proxy_file,
    load_proxy_file_detailed,
    normalize_proxy,
    parse_proxy,
    select_domains,
)


class NormalizeProxyTests(unittest.TestCase):
    def test_skips_only_empty_comments_and_column_headers(self):
        for line in ("", "  \n", "# synthetic comment", "HOST:PORT:LOGIN:PASS", '"host","port","username","password"'):
            with self.subTest(line=line):
                self.assertEqual(normalize_proxy(line), "")
        self.assertEqual(normalize_proxy("password.example.com:8080"), "http://password.example.com:8080")
        self.assertEqual(normalize_proxy("host:pass@port.example.com:80"), "http://host:pass@port.example.com:80")

    def test_all_documented_formats(self):
        cases = {
            "proxy.example.com:8080": "http://proxy.example.com:8080",
            "http://proxy.example.com:8080": "http://proxy.example.com:8080",
            "http://demo:synthetic@proxy.example.com:8080": "http://demo:synthetic@proxy.example.com:8080",
            "socks4://proxy.example.com:1080": "socks4://proxy.example.com:1080",
            "socks5://proxy.example.com:1080": "socks5://proxy.example.com:1080",
            "proxy.example.com:8080:demo:synthetic": "http://demo:synthetic@proxy.example.com:8080",
            "demo:synthetic:proxy.example.com:8080": "http://demo:synthetic@proxy.example.com:8080",
            "demo:1234:proxy.example.com:8080": "http://demo:1234@proxy.example.com:8080",
            "demo:synthetic@proxy.example.com:8080": "http://demo:synthetic@proxy.example.com:8080",
            "proxy.example.com:8080@demo:synthetic": "http://demo:synthetic@proxy.example.com:8080",
            "socks5://proxy.example.com:1080:demo:synthetic": "socks5://demo:synthetic@proxy.example.com:1080",
            "socks4://proxy.example.com:1080:demo:synthetic": "socks4://demo:synthetic@proxy.example.com:1080",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(normalize_proxy(line), expected)
                self.assertEqual(normalize_proxy(expected), expected)

    def test_fallback_and_explicit_scheme(self):
        self.assertEqual(normalize_proxy("192.0.2.10:1080", "socks5"), "socks5://192.0.2.10:1080")
        self.assertEqual(normalize_proxy("HTTPS://PROXY.EXAMPLE.COM:00443", "socks4"), "https://proxy.example.com:443")
        self.assertEqual(normalize_proxy("socks5h://192.0.2.10:1080", "unsupported"), "socks5h://192.0.2.10:1080")
        self.assertEqual(parse_proxy("192.0.2.10:1080", "unsupported").diagnostic.code, "unsupported_scheme")

    def test_credential_meaning_survives_repeated_normalization(self):
        cases = [
            ("http://demo%3Aname:p%40ss%3Aword%25%2f%3f%23@proxy.example.com:8080", "demo:name", "p@ss:word%/?#"),
            ("demo:p@ss:word/?#@proxy.example.com:8080", "demo", "p@ss:word/?#"),
            ("demo:synthetic space@proxy.example.com:8080", "demo", "synthetic space"),
            ("demo:p%2525@proxy.example.com:8080", "demo", "p%25"),
            ("d%C3%A9mo:synth%C3%A9tic@proxy.example.com:8080", "démo", "synthétic"),
            ("demo:@proxy.example.com:8080", "demo", ""),
            ("proxy.example.com:8080:demo:p%40ss", "demo", "p@ss"),
        ]
        for line, username, password in cases:
            with self.subTest(line=line):
                canonical = normalize_proxy(line)
                self.assertEqual(normalize_proxy(canonical), canonical)
                self.assertEqual(unquote(urlsplit(canonical).username), username)
                self.assertEqual(unquote(urlsplit(canonical).password), password)

    def test_ipv4_ipv6_and_dns_hosts(self):
        cases = {
            "192.0.2.10:1": "http://192.0.2.10:1",
            "198.51.100.20:65535": "http://198.51.100.20:65535",
            "[2001:0DB8:0000::1]:8080": "http://[2001:db8::1]:8080",
            "https://demo:synthetic@[2001:db8::2]:443": "https://demo:synthetic@[2001:db8::2]:443",
            "[2001:db8::2]:8080:demo:synthetic": "http://demo:synthetic@[2001:db8::2]:8080",
            "demo:synthetic:[2001:db8::2]:8080": "http://demo:synthetic@[2001:db8::2]:8080",
            "[2001:db8::2]:8080@demo:synthetic": "http://demo:synthetic@[2001:db8::2]:8080",
            "LOCALHOST:8080": "http://localhost:8080",
            "proxy:8080": "http://proxy:8080",
            "PROXY.EXAMPLE.COM.:8080": "http://proxy.example.com.:8080",
            "bücher.example.com:8080": "http://xn--bcher-kva.example.com:8080",
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(normalize_proxy(line), expected)
                self.assertEqual(normalize_proxy(expected), expected)

    def test_generated_encoded_credentials_keep_their_meaning(self):
        rng = random.Random(21)
        alphabet = "abcXYZ012:%@/?#[] +é"
        for _ in range(128):
            username = "demo" + "".join(rng.choices(alphabet, k=12))
            password = "".join(rng.choices(alphabet, k=24))
            encoded = f"{quote(username, safe='')}:{quote(password, safe='')}"
            canonical = normalize_proxy(f"socks5h://{encoded}@[2001:db8::1]:1080")
            self.assertEqual(normalize_proxy(canonical), canonical)
            self.assertEqual(unquote(urlsplit(canonical).username), username)
            self.assertEqual(unquote(urlsplit(canonical).password), password)

    def test_socks_dns_intent_is_explicit(self):
        for scheme, protocol, dns in (
            ("socks5h", "socks5", "remote"),
            ("socks5", "socks5", "local"),
            ("socks4", "socks4", "local"),
            ("http", "http", "proxy"),
            ("https", "https", "proxy"),
        ):
            with self.subTest(scheme=scheme):
                result = parse_proxy(f"{scheme}://proxy.example.com:1080")
                self.assertEqual(result.status, "valid")
                self.assertEqual((result.proxy.scheme, result.proxy.protocol, result.proxy.dns_mode), (scheme, protocol, dns))
                self.assertTrue(result.proxy.url.startswith(scheme + "://"))

    def test_invalid_ports_are_local_diagnostics(self):
        for port in ("0", "65536", "-1", "+80", "1.5", "abc", "", "１２", "9" * 5000):
            with self.subTest(port=port[:16]):
                result = parse_proxy(f"http://demo:synthetic@proxy.example.com:{port}", line_number=12)
                self.assertEqual(result.status, "invalid")
                self.assertEqual(result.diagnostic.code, "invalid_port")
                self.assertEqual(result.diagnostic.line_number, 12)

    def test_invalid_hosts_and_unsupported_input(self):
        cases = {
            "ftp://proxy.example.com:80": "unsupported_scheme",
            "not a proxy": "invalid_format",
            "proxy.example.com": "invalid_format",
            "203.0.113.999:80": "invalid_host",
            "192.000.2.1:80": "invalid_host",
            "[192.0.2.1]:80": "invalid_host",
            "[2001:db8::xyz]:80": "invalid_host",
            "[fe80::1%25eth0]:80": "invalid_host",
            "2001:db8::1:80": "invalid_format",
            "http://proxy.example.com:80/path": "invalid_port",
            "http://proxy.example.com:80?query": "invalid_port",
            "http://proxy.example.com:80#fragment": "invalid_port",
            "bad_host.example.com:80": "invalid_host",
            "-proxy.example.com:80": "invalid_host",
            "proxy..example.com:80": "invalid_host",
            ".example.com:80": "invalid_host",
            "proxy\texample.com:80": "invalid_format",
        }
        for line, code in cases.items():
            with self.subTest(line=line):
                result = parse_proxy(line, line_number=5)
                self.assertEqual(result.status, "invalid")
                self.assertEqual(result.diagnostic.code, code)
                self.assertEqual(result.diagnostic.line_number, 5)
                with self.assertRaises(ProxyParseError) as error:
                    normalize_proxy(line)
                self.assertEqual(error.exception.diagnostic.code, code)

    def test_invalid_credentials(self):
        for auth in ("demo", ":synthetic", "demo:p%ss", "demo:p%", "demo:p%FF", "demo:p%00", "demo:p%0a", "demo:p%7F", "demo:p\ud800"):
            with self.subTest(auth=auth):
                result = parse_proxy(f"{auth}@proxy.example.com:8080")
                self.assertEqual(result.status, "invalid")
                self.assertEqual(result.diagnostic.code, "invalid_credentials")

    def test_bad_host_first_endpoint_is_not_reinterpreted_as_credentials(self):
        for line, code in (
            ("proxy.example.com:0:demo:8080", "invalid_port"),
            ("proxy.example.com:65536:demo:8080", "invalid_port"),
            ("proxy.example.com:invalid:demo:8080", "invalid_port"),
            ("203.0.113.999:80:demo:8080", "invalid_host"),
            ("http://demo:1234@proxy.example.com:invalid", "invalid_port"),
            ("http://demo:1234@bad_host.example.com:80", "invalid_host"),
            ("http://demo:1234@proxy:invalid", "invalid_port"),
        ):
            with self.subTest(line=line):
                result = parse_proxy(line)
                self.assertEqual(result.status, "invalid")
                self.assertEqual(result.diagnostic.code, code)

    def test_diagnostics_exceptions_and_repr_do_not_echo_credentials(self):
        secret = "synthetic-secret-please-redact"
        line = f"http://demo:{secret}@proxy.example.com:65536"
        result = parse_proxy(line, line_number=7)
        with self.assertRaises(ProxyParseError) as error:
            normalize_proxy(line)
        self.assertNotIn(secret, repr(result))
        self.assertNotIn(secret, str(error.exception))
        self.assertNotIn(secret, repr(error.exception))
        valid = parse_proxy(f"http://demo:{secret}@proxy.example.com:8080")
        self.assertNotIn(secret, repr(valid))


class LoadProxyFileTests(unittest.TestCase):
    def test_detailed_results_retain_order_lines_and_duplicates(self):
        with TemporaryDirectory() as tmp_dir:
            file = Path(tmp_dir) / "synthetic.txt"
            file.write_text(
                "# Synthetic inputs only\n\nHOST:PORT:LOGIN:PASS\n"
                "PROXY.EXAMPLE.COM:08080\nproxy.example.com:8080\n"
                "203.0.113.10:3128\nftp://proxy.example.com:80\n"
                "proxy.example.com:65536\nsocks5h://[2001:db8::1]:1080\n"
                "demo:p%40ss@proxy.example.com:8080\n"
                "demo:p@ss@proxy.example.com:8080\n", encoding="utf-8",
            )
            result = load_proxy_file_detailed(file)
            self.assertEqual([entry.line_number for entry in result.entries], list(range(1, 12)))
            self.assertEqual([entry.diagnostic.code for entry in result.entries[:3]], ["comment", "empty", "header"])
            self.assertEqual(result.skipped_lines, 3)
            self.assertEqual(result.invalid_lines, 2)
            self.assertEqual(result.duplicate_count, 2)
            self.assertEqual(result.entries[4].duplicate_of, 4)
            self.assertEqual(result.entries[10].duplicate_of, 10)
            self.assertEqual(result.proxies[:3], ["http://proxy.example.com:8080", "http://proxy.example.com:8080", "http://203.0.113.10:3128"])
            self.assertEqual(len(result.proxies), 6)
            with self.assertRaises(ProxyParseError) as error:
                load_proxy_file(file)
            self.assertEqual(error.exception.diagnostic.line_number, 7)
            self.assertEqual(error.exception.diagnostic.code, "unsupported_scheme")

    def test_compatibility_loader_preserves_duplicates_and_skipped_count(self):
        with TemporaryDirectory() as tmp_dir:
            file = Path(tmp_dir) / "synthetic.txt"
            file.write_text("# headerless list\n192.0.2.10:1080\n192.0.2.10:1080\n", encoding="utf-8")
            proxies, skipped = load_proxy_file(file, "socks5")
            self.assertEqual(proxies, ["socks5://192.0.2.10:1080"] * 2)
            self.assertEqual(skipped, 1)

    def test_auth_and_dns_differences_are_not_collapsed(self):
        with TemporaryDirectory() as tmp_dir:
            file = Path(tmp_dir) / "synthetic.txt"
            file.write_text("\n".join([
                "socks5://proxy.example.com:1080", "socks5h://proxy.example.com:1080",
                "demo:synthetic-a@proxy.example.com:1080", "demo:synthetic-b@proxy.example.com:1080",
            ]), encoding="utf-8")
            result = load_proxy_file_detailed(file)
            self.assertEqual(result.duplicate_count, 0)
            self.assertEqual(len(result.proxies), 4)


class DomainTests(unittest.TestCase):
    def test_loads_domains_from_json_objects(self):
        with TemporaryDirectory() as tmp_dir:
            domains_file = Path(tmp_dir) / "domains.json"
            domains_file.write_text(
                json.dumps([{"domain": "example.com"}, {"domain": "example.org"}]),
                encoding="utf-8",
            )

            self.assertEqual(load_domains(domains_file), ["https://example.com", "https://example.org"])

    def test_selects_all_domains(self):
        self.assertEqual(select_domains(["a.test", "b.test"], "all"), ["a.test", "b.test"])

    def test_selects_random_domain_sample(self):
        with patch("proxy_parser.random.sample", return_value=["b.test"]) as sample:
            self.assertEqual(select_domains(["a.test", "b.test"], "1"), ["b.test"])
        sample.assert_called_once_with(["a.test", "b.test"], 1)

    def test_rejects_zero_domain_count(self):
        with self.assertRaises(ValueError):
            select_domains(["a.test"], "0")


if __name__ == "__main__":
    unittest.main()
