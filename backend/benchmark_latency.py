"""
Measures the median added latency of the two-stage URL threat classifier.

Run from the backend/ directory (with your .env present so the Gemini key loads):

    python benchmark_latency.py

It times scan_url_safety() over a realistic mix of URLs -- some caught by the
cheap heuristic pre-filter (Stage 1, no LLM call) and some escalated to Gemini
(Stage 2) -- then prints the per-URL timings, how many hit each stage, and the
median. Use the median it prints as the "~X ms" figure on your resume.
"""
import time
import statistics

from main import scan_url_safety, ai_client, _heuristic_prefilter

# A realistic mix: obvious cases (handled by the pre-filter) + ambiguous real
# domains (escalated to the LLM).
SAMPLE_URLS = [
    "https://paypal-secure-update-signin.com",   # obvious -> Stage 1
    "https://free-money-hack.net",               # obvious -> Stage 1
    "https://my-test-domain-sketchy.com",        # obvious -> Stage 1
    "https://www.wikipedia.org",                 # ambiguous -> Stage 2
    "https://github.com/Udit024-code",           # ambiguous -> Stage 2
    "https://news.ycombinator.com",              # ambiguous -> Stage 2
    "https://arxiv.org/abs/1706.03762",          # ambiguous -> Stage 2
    "https://www.google.com/search?q=hello",     # ambiguous -> Stage 2
]


def main():
    print(f"Gemini client active: {bool(ai_client)}")
    print(f"Classifying {len(SAMPLE_URLS)} URLs...\n")

    timings = []
    stage1 = stage2 = 0
    for url in SAMPLE_URLS:
        _, _, confident = _heuristic_prefilter(url)
        stage = "Stage 1 (heuristic)" if confident else "Stage 2 (LLM)"
        if confident:
            stage1 += 1
        else:
            stage2 += 1

        start = time.perf_counter()
        status, reason = scan_url_safety(url)
        elapsed_ms = (time.perf_counter() - start) * 1000
        timings.append(elapsed_ms)

        print(f"[{elapsed_ms:8.1f} ms] {stage:20} {status:11} {url}")

    print("\n" + "-" * 60)
    print(f"Classifications (N)     : {len(timings)}")
    print(f"  handled by Stage 1    : {stage1}  (no LLM call)")
    print(f"  escalated to Stage 2  : {stage2}")
    print(f"Median added latency    : {statistics.median(timings):.0f} ms   <-- use this as ~X ms")
    print(f"Mean added latency      : {statistics.mean(timings):.0f} ms")
    print(f"Min / Max               : {min(timings):.0f} ms / {max(timings):.0f} ms")


if __name__ == "__main__":
    main()
