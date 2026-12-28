import json

import pytest

from app.agent.tools import catalog_tools
from app.entity.db_models import (
    DatasetClassMapping,
    DatasetVersion,
    DetectionScene,
    ModelVersion,
    Product,
    ProductPrice,
    User,
)


@pytest.fixture
def price_data(db_session, monkeypatch):
    """两个版本各有价目数据：当前默认模型绑定 v-current，另一个版本 v-old。"""
    user = User(username="catalog_user", email="catalog@example.com", hashed_password="x", is_active=True)
    scene = DetectionScene(name="catalog-scene", display_name="价目场景", category="retail", class_names=["cola"])
    db_session.add_all([user, scene])
    db_session.flush()
    current = DatasetVersion(
        scene_id=scene.id, version="v-current", name="当前版本", status="published",
        storage_path="dataset_versions/v-current", data_yaml_path="data.yaml",
        class_count=2, is_current=True, created_by=user.id,
    )
    old = DatasetVersion(
        scene_id=scene.id, version="v-old", name="旧版本", status="published",
        storage_path="dataset_versions/v-old", data_yaml_path="data.yaml",
        class_count=1, is_current=False, created_by=user.id,
    )
    cola = Product(product_key="catalog:cola", name="可口可乐500ml", sku_name="cola", barcode="6901234567890")
    sprite = Product(product_key="catalog:sprite", name="雪碧330ml", sku_name="sprite", barcode="6901234567891")
    db_session.add_all([current, old, cola, sprite])
    db_session.flush()
    db_session.add_all([
        DatasetClassMapping(
            dataset_version_id=current.id, class_index=0, product_id=cola.id,
            product_key=cola.product_key, category_id=401, class_name="cola", display_name="可口可乐500ml",
        ),
        DatasetClassMapping(
            dataset_version_id=current.id, class_index=1, product_id=sprite.id,
            product_key=sprite.product_key, category_id=402, class_name="sprite", display_name="雪碧330ml",
        ),
        DatasetClassMapping(
            dataset_version_id=old.id, class_index=0, product_id=cola.id,
            product_key=cola.product_key, category_id=401, class_name="cola", display_name="可口可乐500ml",
        ),
        ProductPrice(product_id=cola.id, category_id=401, sku_name="cola", name="可口可乐500ml", unit_price=3.5, currency="CNY"),
    ])
    db_session.add(
        ModelVersion(
            scene_id=scene.id, dataset_version_id=current.id, version="m-current",
            model_name="yolov11n", status="active", is_default=True,
            model_path="models/m-current.pt",
        )
    )
    db_session.commit()

    # 工具内部使用 SessionLocal 创建会话，测试时替换为测试库会话。
    monkeypatch.setattr(catalog_tools, "SessionLocal", lambda: db_session)
    return {"current": current, "old": old, "cola": cola, "sprite": sprite}


def _tool(name):
    return next(item for item in catalog_tools.build_catalog_tools(1, "session") if item.name == name)


def test_list_product_prices_defaults_to_default_model_dataset(price_data):
    result = json.loads(_tool("list_product_prices").invoke({}))

    assert result["dataset_version_id"] == price_data["current"].id
    assert result["is_default_scope"] is True
    names = {item["name"] for item in result["items"]}
    assert names == {"可口可乐500ml", "雪碧330ml"}
    cola = next(item for item in result["items"] if item["name"] == "可口可乐500ml")
    assert cola["unit_price"] == 3.5
    sprite = next(item for item in result["items"] if item["name"] == "雪碧330ml")
    assert sprite["has_price"] is False


def test_list_product_prices_explicit_version_keeps_scope(price_data):
    result = json.loads(
        _tool("list_product_prices").invoke({"dataset_version_id": price_data["old"].id})
    )

    assert result["dataset_version_id"] == price_data["old"].id
    assert result["is_default_scope"] is False
    assert [item["name"] for item in result["items"]] == ["可口可乐500ml"]


def test_search_product_prices_across_versions(price_data):
    result = json.loads(_tool("search_product_prices").invoke({"keyword": "可乐"}))

    assert result["matched_versions"] == 2
    by_version = {group["version"]: group for group in result["groups"]}
    assert by_version["v-current"]["is_default_scope"] is True
    assert by_version["v-current"]["is_current"] is True
    assert by_version["v-old"]["is_default_scope"] is False
    assert by_version["v-old"]["items"][0]["unit_price"] == 3.5


def test_search_product_prices_keyword_filters_versions(price_data):
    result = json.loads(_tool("search_product_prices").invoke({"keyword": "雪碧"}))

    assert result["matched_versions"] == 1
    assert result["groups"][0]["version"] == "v-current"
    assert result["groups"][0]["items"][0]["has_price"] is False


def test_read_scope_cannot_fall_back_or_expand(price_data):
    target = price_data["old"].id
    current = price_data["current"].id
    assert catalog_tools.price_query_version(f"只报数据集版本 #{target} 的可乐单价") == target
    tools = {t.name: t for t in catalog_tools.build_catalog_tools(1, "session", read_version=target)}
    assert "search_product_prices" not in tools
    lookup = tools["list_product_prices"]
    default = json.loads(lookup.invoke({}))
    assert default["dataset_version_id"] == target and not default["is_default_scope"]
    assert not json.loads(lookup.invoke({"keyword": "雪碧"}))["items"]
    wrong = json.loads(lookup.invoke({"dataset_version_id": current}))
    assert "error" in wrong and "items" not in wrong
    assert _tool("search_product_prices")  # A new, unscoped request remains independent.


@pytest.mark.parametrize("message", [
    "比较版本42和当前版的售价", "查询版本2、5的价格", "跨数据集搜索版本4同名商品价格",
    "把版本23的苹果改价", "按上轮版本报价", "模型版本3中的价格", "版本2.1的价格",
    "版本9以外的价格", "旧版3不用了，查最新价格", "查版本1b的价格",
])
def test_no_implicit_price_scope_for_ambiguous_requests(message):
    assert catalog_tools.price_query_version(message) is None


@pytest.mark.parametrize("text, expected", [
    ("另一个门店是71。本店69需要同时读取版本详情和单价。", 69),
    ("仅查数据集69，排除版本71，并行查询详情和价格", 69),
    ("仅查数据集69，排除版本71，并行查询详情和改价", None),
    ("同时比较版本69与版本71的详情和价格", None),
    ("本店69同时查详情与价格，另一家店是71或72", None),
    ("仅查版本69，忽略版本71，同时查详情与价格，商品5", None),
])
def test_parallel_price_scope(text, expected):
    assert catalog_tools.price_query_version(text) == expected


@pytest.mark.parametrize("query, expected", [
    ("版本32并行查询详情和商品价格", 32),
    ("上批编号是42，本批编号32才需要，分头查详情及价格", 32),
    ("上一批编号42作备注，数据集32是本次目标，并行读取详情和单价", 32),
    ("只取编号32的版本详情和现价，两项互不依赖，编号42是上期的", 32),
    ("本批32与上批42，同时查详情和价格", None),
    ("上批编号42和本批编号32都要，同时查询详情和价格", None),
    ("只查本批32，忽略上批42，同时查详情和改价", None),
    ("并行查详情和价格，上批编号42才需要，本批32不用", None),
    ("仅查本批32，上一批32是备注，并行查询详情与价格", None),
])
def test_previous_batch_does_not_change_unrelated_read_scope(query, expected):
    assert catalog_tools.price_query_version(query) == expected
