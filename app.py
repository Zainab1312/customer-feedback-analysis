
import os
import json
import uuid
from datetime import datetime, timezone


import psycopg2
from psycopg2.extras import Json, RealDictCursor
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
from langdetect import detect, LangDetectException
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.environ.get("DATABASE_URL")

app = Flask(__name__, static_folder="frontend/public")
CORS(app)

analyzer = SentimentIntensityAnalyzer()


DATABASE_URL = os.environ.get("DATABASE_URL")


def get_db_connection():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    return psycopg2.connect(
        DATABASE_URL,
        sslmode="require"
    )


def analyze_text(text):
    import re
    from collections import Counter

    scores = analyzer.polarity_scores(text)

    if scores["pos"] > scores["neg"] and scores["pos"] > 0.05:
        sentiment = "POSITIVE"
    elif scores["neg"] > scores["pos"] and scores["neg"] > 0.05:
        sentiment = "NEGATIVE"
    else:
        sentiment = "NEUTRAL"

    stop_words = {
        "the", "is", "a", "an", "and", "or", "but", "to",
        "of", "in", "on", "for", "with", "was", "were",
        "it", "this", "that", "my", "i", "we", "our",
        "you", "your", "are", "be", "at", "as", "very"
    }

    words = re.findall(r"\b[a-zA-Z]{3,}\b", text.lower())
    keywords = [word for word in words if word not in stop_words]

    counts = Counter(keywords).most_common(5)

    key_phrases = [
        {
            "text": word,
            "score": round(count / max(1, len(keywords)), 4)
        }
        for word, count in counts
    ]

    try:
        language_code = detect(text)
    except LangDetectException:
        language_code = "en"

    words = re.findall(r"\b[A-Z][a-z]+\b", text)

    excluded_words = {
        "The", "A", "An", "I", "It", "This", "That",
        "These", "Those", "Excellent", "Great", "Good",
        "Very", "Happy", "Friendly", "Helpful", "Fast"
    }

    entities = []

    for word in words:
        if word not in excluded_words:
            entities.append({
                "text": word,
                "type": "POSSIBLE_NAME",
                "score": 0.5
            })

    entities = entities[:5]

    return {
        "sentiment": sentiment,
        "sentiment_scores": {
            "positive": scores["pos"],
            "negative": scores["neg"],
            "neutral": scores["neu"],
            "mixed": 0.0
        },
        "key_phrases": key_phrases,
        "entities": entities,
        "language": {
            "language_code": language_code,
            "score": 1.0
        }
    }


@app.route("/")
def home():
    return send_from_directory("frontend/public", "index.html")


@app.route("/<path:filename>")
def frontend_files(filename):
    return send_from_directory("frontend/public", filename)


@app.route("/api/analyze", methods=["POST"])
def analyze_feedback():
    data = request.get_json(silent=True) or {}

    feedback = data.get("feedback", "").strip()
    customer_id = data.get("customer_id", "anonymous")
    metadata = data.get("metadata", {})

    if not feedback:
        return jsonify({"error": "Feedback text is required"}), 400

    if len(feedback) > 5000:
        return jsonify({"error": "Feedback exceeds 5000 characters"}), 400

    try:
        analysis = analyze_text(feedback)

        result = {
            "feedback_id": f"feedback_{uuid.uuid4().hex}",
            "customer_id": customer_id,
            "feedback_text": feedback,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **analysis,
            "metadata": metadata
        }

        with get_db_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO feedback (
                        feedback_id, customer_id, feedback_text,
                        timestamp, sentiment, sentiment_scores,
                        key_phrases, entities, language, metadata
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        result["feedback_id"],
                        customer_id,
                        feedback,
                        result["timestamp"],
                        result["sentiment"],
                        Json(result["sentiment_scores"]),
                        Json(result["key_phrases"]),
                        Json(result["entities"]),
                        Json(result["language"]),
                        Json(metadata)
                    )
                )

        return jsonify(result)

    except Exception as error:
        app.logger.exception("Feedback analysis failed")
        return jsonify({"error": "Unable to analyze or save feedback"}), 500


@app.route("/api/analytics", methods=["GET"])
def get_analytics():
    try:
        limit = min(max(request.args.get("limit", 50, type=int), 1), 1000)

        with get_db_connection() as connection:
            with connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute(
                    """
                    SELECT * FROM feedback
                    ORDER BY timestamp DESC
                    LIMIT %s
                    """,
                    (limit,)
                )
                items = cursor.fetchall()

        distribution = {
            "POSITIVE": 0,
            "NEGATIVE": 0,
            "NEUTRAL": 0,
            "MIXED": 0
        }

        avg_scores = {
            "positive": 0.0,
            "negative": 0.0,
            "neutral": 0.0,
            "mixed": 0.0
        }

        category_breakdown = {}
        customers = {}

        for item in items:
            sentiment = item["sentiment"]
            distribution[sentiment] = distribution.get(sentiment, 0) + 1

            scores = item["sentiment_scores"] or {}
            for key in avg_scores:
                avg_scores[key] += scores.get(key, 0)

            metadata = item["metadata"] or {}
            category = metadata.get("category") or "uncategorized"
            category_breakdown.setdefault(
                category,
                {"POSITIVE": 0, "NEGATIVE": 0, "NEUTRAL": 0, "MIXED": 0}
            )
            category_breakdown[category][sentiment] += 1

            customer = item["customer_id"]
            customers[customer] = customers.get(customer, 0) + 1

        total = len(items)

        if total:
            avg_scores = {
                key: round(value / total, 4)
                for key, value in avg_scores.items()
            }

        for item in items:
            item["timestamp"] = item["timestamp"].isoformat()

        return jsonify({
            "total_feedback": total,
            "sentiment_distribution": distribution,
            "average_sentiment_scores": avg_scores,
            "category_breakdown": category_breakdown,
            "top_customers": [
                {"customer_id": customer, "feedback_count": count}
                for customer, count in sorted(
                    customers.items(), key=lambda x: x[1], reverse=True
                )[:10]
            ],
            "recent_feedback": items[:10],
            "timestamp": datetime.now(timezone.utc).isoformat()
        })

    except Exception:
        app.logger.exception("Analytics retrieval failed")
        return jsonify({"error": "Unable to retrieve analytics"}), 500


@app.route("/health")
def health():
    return jsonify({"status": "healthy"})


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000)),
        debug=True
    )

