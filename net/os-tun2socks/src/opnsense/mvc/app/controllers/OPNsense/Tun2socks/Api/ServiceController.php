<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Tun2socks\Api;

use OPNsense\Base\ApiMutableServiceControllerBase;
use OPNsense\Core\Backend;

class ServiceController extends ApiMutableServiceControllerBase
{
    protected static $internalServiceClass = '\OPNsense\Tun2socks\Tun2socks';
    protected static $internalServiceName = 'tun2socks';
    protected static $internalServiceTemplate = 'OPNsense/Tun2socks';
    protected static $internalServiceEnabled = 'tunnel.enabled';

    /**
     * Log file the daemon writes to (rc.d daemon -o follows the same
     * setting). Both tail and clear take it from the model so they can
     * never disagree with each other or with the daemon.
     */
    private function logFile()
    {
        $path = trim((string)$this->getModel()->misc->log_file);
        return $path !== '' ? $path : '/var/log/tun2socks.log';
    }

    /**
     * Tail the tun2socks log (last 100 lines), with epoch timestamps
     * humanized for display. The log file itself is never rewritten.
     */
    public function logAction()
    {
        $response = '';
        if ($this->request->isPost()) {
            $response = (new Backend())->configdpRun('tun2socks log', [$this->logFile()]);
        }
        return ['response' => $this->humanizeLogTimestamps((string)$response)];
    }

    /**
     * tun2socks (xjasonlyu, zap production encoder) writes one JSON
     * object per line with "ts" as epoch seconds (float), e.g.
     * {"level":"info","ts":1797215339.123,"msg":"..."}. Rewrite that
     * value in place to readable box-local time so the log page is
     * scannable. The rest of the line stays byte-identical: no
     * decode/re-encode round trip, which would reformat numbers and
     * unicode. Conversion happens here (not in the browser) so the
     * timezone is the box's, not the viewer's. Plain-text lines
     * (daemon/Go runtime noise) only get a leading epoch converted;
     * anything unrecognized is returned unchanged.
     */
    private function humanizeLogTimestamps($log)
    {
        if ($log === '') {
            return $log;
        }
        $parts = preg_split('/(\r\n|\r|\n)/', $log, -1, PREG_SPLIT_DELIM_CAPTURE);
        foreach ($parts as $i => $part) {
            if ($i % 2 === 0) {
                $parts[$i] = $this->humanizeLogLine($part);
            }
        }
        return implode('', $parts);
    }

    private function humanizeLogLine($line)
    {
        $trimmed = ltrim($line);
        if ($trimmed !== '' && $trimmed[0] === '{') {
            $decoded = json_decode($trimmed, true);
            if (!is_array($decoded) || !isset($decoded['ts']) ||
                !(is_int($decoded['ts']) || is_float($decoded['ts']) ||
                  (is_string($decoded['ts']) && is_numeric($decoded['ts'])))) {
                return $line;
            }
            $formatted = $this->formatEpoch((float)$decoded['ts']);
            if ($formatted === null) {
                return $line;
            }
            $done = false;
            $result = preg_replace_callback(
                '/("ts"\s*:\s*)"?(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"?/',
                function ($m) use ($decoded, $formatted, &$done) {
                    // Only the top-level ts value: a lookalike inside
                    // e.g. msg text has a different value, skip it and
                    // keep looking for the real one.
                    if ($done ||
                        abs((float)$m[2] - (float)$decoded['ts']) >
                            max(1e-6, abs((float)$decoded['ts']) * 1e-15)) {
                        return $m[0];
                    }
                    $done = true;
                    return $m[1] . '"' . $formatted . '"';
                },
                $line
            );
            return $done ? $result : $line;
        }
        // Plain text: convert a leading epoch (10-digit seconds or
        // 13-digit millis, optionally bracketed) and nothing else, so
        // numbers elsewhere in the line are never mistaken for a time.
        return preg_replace_callback(
            '/^(\s*\[?)(\d{10}|\d{13})(\.\d+)?(?=[\s\|\]]|$)/',
            function ($m) {
                $formatted = $this->formatEpoch((float)($m[2] . ($m[3] ?? '')));
                return $formatted === null ? $m[0] : $m[1] . $formatted;
            },
            $line,
            1
        );
    }

    /**
     * Epoch value to 'Y-m-d H:i:s[.mmm]' in box-local time (PHP
     * timezone follows the OPNsense system timezone), or null when the
     * value is not a plausible log timestamp. Unit is taken from the
     * magnitude: zap writes seconds, but millis/micros/nanos from
     * other builds or engines are tolerated.
     */
    private function formatEpoch($value)
    {
        $seconds = (float)$value;
        if (!is_finite($seconds) || $seconds < 0) {
            return null;
        }
        if ($seconds >= 1e17) {
            $seconds /= 1e9;
        } elseif ($seconds >= 1e14) {
            $seconds /= 1e6;
        } elseif ($seconds >= 1e11) {
            $seconds /= 1e3;
        }
        if ($seconds > 4102444800) { // past 2100-01-01 UTC: not a log ts
            return null;
        }
        $whole = (int)floor($seconds);
        $millis = (int)round(($seconds - $whole) * 1000);
        if ($millis === 1000) {
            $whole++;
            $millis = 0;
        }
        $text = date('Y-m-d H:i:s', $whole);
        if ($millis > 0) {
            $text .= sprintf('.%03d', $millis);
        }
        return $text;
    }

    public function clearLogAction()
    {
        $response = '';
        if ($this->request->isPost()) {
            $response = trim((new Backend())->configdpRun('tun2socks clear_log', [$this->logFile()]));
        }
        return ['response' => $response];
    }
}
