from datetime import datetime, timezone
from connector_demo.sdk import Source, Table, HttpReader, RequestSpec

BASE_URL = "https://hacker-news.firebaseio.com/v0"

def timestamp(value):
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()

class StoryIDsReader(HttpReader):
    name = "story_ids"
    use_cache = True
    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url=BASE_URL + "/topstories.json")
    def parse_response(self, ctx, response, stream_slice):
        values = response.json()
        if not isinstance(values, list):
            raise ValueError("topstories 应返回 ID 数组")
        for rank, identifier in enumerate(values[:3], start=1):
            yield {"id": identifier, "rank": rank}

class StoriesReader(HttpReader):
    name = "stories_api"
    use_cache = True
    tables = [Table(name="stories", schema={"id": "INTEGER", "rank": "INTEGER", "title": "STRING",
              "url": "STRING", "author": "STRING", "score": "INTEGER", "comment_count": "INTEGER", "created_at": "STRING"},
              primary_key=["id"], sync_mode="full_refresh")]
    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url=BASE_URL + f"/item/{stream_slice['parent']['id']}.json")
    def parse_response(self, ctx, response, stream_slice):
        story = response.json()
        if story is None or story.get("deleted") or story.get("dead"):
            return
        ctx.emit(table="stories", record={"id": story["id"], "rank": stream_slice["parent"]["rank"],
            "title": story.get("title", ""), "url": story.get("url", ""), "author": story.get("by", ""),
            "score": story.get("score", 0), "comment_count": story.get("descendants", 0), "created_at": timestamp(story["time"])})
        if story.get("kids"):
            yield {"story_id": story["id"], "comment_id": story["kids"][0]}

class CommentsReader(HttpReader):
    name = "comments_api"
    tables = [Table(name="comments", schema={"id": "INTEGER", "story_id": "INTEGER", "parent_id": "INTEGER",
              "author": "STRING", "text": "STRING", "created_at": "STRING"}, primary_key=["id"], sync_mode="full_refresh")]
    def build_request(self, ctx, stream_slice, next_page_token=None):
        return RequestSpec(url=BASE_URL + f"/item/{stream_slice['parent']['comment_id']}.json")
    def parse_response(self, ctx, response, stream_slice):
        row = response.json()
        if row is None or row.get("deleted") or row.get("dead"):
            return
        ctx.emit(table="comments", record={"id": row["id"], "story_id": stream_slice["parent"]["story_id"],
            "parent_id": row["parent"], "author": row.get("by", ""), "text": row.get("text", ""), "created_at": timestamp(row["time"])})

ids = StoryIDsReader()
stories = StoriesReader(parent=ids)
comments = CommentsReader(parent=stories)
source = Source(name="Hacker News · HttpReader", readers=[ids, stories, comments])
