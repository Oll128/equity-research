"""
Scrape all tweets from a specific Twitter/X user in the last 24 hours using the SocialData API.

Usage:
    python tools/scrape_user_tweets.py aleabitoreddit
    python tools/scrape_user_tweets.py aleabitoreddit --date 2026-04-23
"""

import argparse
import json
import os
import sys
from datetime import date as date_cls, datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv()

API_BASE = "https://api.socialdata.tools"
SEARCH_ENDPOINT = f"{API_BASE}/twitter/search"


def get_api_key():
    key = os.getenv("SOCIALDATA_API_KEY", "").strip()
    if not key:
        print("Error: SOCIALDATA_API_KEY is not set in .env")
        print("Sign up at https://socialdata.tools and add your API key to .env")
        sys.exit(1)
    return key


def search_user_tweets(username, api_key, target_day=None):
    """Search tweets from a user. If target_day is None, searches the last 24h.
    If target_day is a date, searches that UTC day (00:00 → +24h)."""
    if target_day is None:
        since_date = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d")
        query = f"from:{username} -is:retweet since:{since_date}"
    else:
        next_day = target_day + timedelta(days=1)
        query = (
            f"from:{username} -is:retweet "
            f"since:{target_day.strftime('%Y-%m-%d')} "
            f"until:{next_day.strftime('%Y-%m-%d')}"
        )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    params = {"query": query, "type": "Latest"}

    all_tweets = []
    cursor = None

    # Paginate through all results to capture every tweet in the window
    for _ in range(10):
        if cursor:
            params["cursor"] = cursor

        resp = requests.get(SEARCH_ENDPOINT, headers=headers, params=params, timeout=60)

        if resp.status_code == 401:
            print("Error: Invalid API key. Check your SOCIALDATA_API_KEY in .env")
            sys.exit(1)
        elif resp.status_code == 402:
            print("Error: Insufficient credits on your SocialData account.")
            print("Top up at https://socialdata.tools")
            sys.exit(1)
        elif resp.status_code == 429:
            print("Error: Rate limited. Wait a few minutes and try again.")
            sys.exit(1)
        elif resp.status_code != 200:
            print(f"Error: API returned status {resp.status_code}")
            print(resp.text[:500])
            sys.exit(1)

        data = resp.json()
        tweets = data.get("tweets", [])
        if not tweets:
            break

        all_tweets.extend(tweets)
        cursor = data.get("next_cursor")
        if not cursor:
            break

    return all_tweets


def calculate_engagement(tweet):
    """Score a tweet: likes + (retweets * 2) + replies."""
    likes = tweet.get("favorite_count", 0) or 0
    retweets = tweet.get("retweet_count", 0) or 0
    replies = tweet.get("reply_count", 0) or 0
    return likes + (retweets * 2) + replies


def _parse_tweet_time(created):
    if not created:
        return None
    try:
        if "T" in created:
            return datetime.fromisoformat(created.replace("Z", "+00:00"))
        return datetime.strptime(created, "%a %b %d %H:%M:%S %z %Y")
    except ValueError:
        return None


def filter_last_24h(tweets):
    """Keep only tweets published within the last 24 hours."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    filtered = []
    for t in tweets:
        tweet_time = _parse_tweet_time(t.get("tweet_created_at", ""))
        if tweet_time and tweet_time >= cutoff:
            filtered.append(t)
    return filtered


def filter_specific_day(tweets, target_day):
    """Keep tweets published on a specific UTC calendar day."""
    start = datetime.combine(target_day, datetime.min.time(), tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    filtered = []
    for t in tweets:
        tweet_time = _parse_tweet_time(t.get("tweet_created_at", ""))
        if tweet_time and start <= tweet_time < end:
            filtered.append(t)
    return filtered


def extract_images(tweet):
    """Extract photo URLs from tweet media entities."""
    images = []
    # Check extended_entities first (has all media), fall back to entities
    media_list = (
        tweet.get("extended_entities", {}).get("media", [])
        or tweet.get("entities", {}).get("media", [])
    )
    for media in media_list:
        if media.get("type") == "photo":
            url = media.get("media_url_https") or media.get("media_url", "")
            if url:
                images.append(url)
    return images


def strip_media_urls(text, tweet):
    """Remove t.co media URLs from tweet text since we display images directly."""
    media_list = (
        tweet.get("extended_entities", {}).get("media", [])
        or tweet.get("entities", {}).get("media", [])
    )
    for media in media_list:
        tco_url = media.get("url", "")
        if tco_url:
            text = text.replace(tco_url, "").strip()
    return text


def format_tweets(raw_tweets):
    """Format tweets as clean dicts sorted by engagement (highest first)."""
    formatted = []
    for t in raw_tweets:
        user = t.get("user", {})
        screen_name = user.get("screen_name", "unknown")
        tweet_id = t.get("id_str", "")
        images = extract_images(t)
        text = t.get("full_text", "")
        if images:
            text = strip_media_urls(text, t)
        formatted.append({
            "text": text,
            "username": screen_name,
            "name": user.get("name", ""),
            "created_at": t.get("tweet_created_at", ""),
            "likes": t.get("favorite_count", 0) or 0,
            "retweets": t.get("retweet_count", 0) or 0,
            "replies": t.get("reply_count", 0) or 0,
            "views": t.get("views_count", 0) or 0,
            "engagement_score": calculate_engagement(t),
            "url": f"https://x.com/{screen_name}/status/{tweet_id}",
            "images": images,
        })

    formatted.sort(key=lambda x: x["engagement_score"], reverse=True)
    return formatted


def main(username, target_day=None):
    api_key = get_api_key()
    if target_day is None:
        label_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        print(f"Searching tweets from @{username} (last 24h)...")
    else:
        label_date = target_day.strftime("%Y-%m-%d")
        print(f"Searching tweets from @{username} on {label_date} (UTC day)...")

    raw = search_user_tweets(username, api_key, target_day=target_day)
    if target_day is None:
        filtered = filter_last_24h(raw)
        window_label = "last 24h"
    else:
        filtered = filter_specific_day(raw, target_day)
        window_label = f"day {label_date}"
    tweets = format_tweets(filtered)
    print(f"  Found {len(raw)} tweets, {len(filtered)} in {window_label}")

    results = {"date": label_date, "username": username, "tweets": tweets}

    tmp_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    output_path = os.path.join(tmp_dir, f"user_tweets_{username}_{label_date}.json")

    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    print(f"\nSaved to {output_path}")
    return output_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Scrape all tweets from a Twitter/X user.")
    parser.add_argument("username", help="Twitter/X handle without @")
    parser.add_argument(
        "--date",
        help="Target UTC day YYYY-MM-DD (default: last 24 hours)",
        default=None,
    )
    args = parser.parse_args()

    day = None
    if args.date:
        try:
            day = datetime.strptime(args.date, "%Y-%m-%d").date()
        except ValueError:
            print(f"Error: --date must be YYYY-MM-DD, got {args.date!r}")
            sys.exit(1)

    main(args.username, target_day=day)
