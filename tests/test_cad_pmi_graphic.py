"""PMI の図形（STEP の POLYLINE で書かれた文字のストローク）を折れ線にするとき、実際の頂点を通ること。

NX が AP214 で書く注記は文字を POLYLINE で描いており、OCCT では次数 1 の B-spline の 1 本のエッジになる。
以前は等間隔に 16 分割していたため頂点を通らず、字形の角が潰れて文字として読めなかった。
"""

from __future__ import annotations

import pytest

pytest.importorskip("OCP")

from OCP.BRepAdaptor import BRepAdaptor_Curve  # noqa: E402
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge  # noqa: E402
from OCP.Geom import Geom_BSplineCurve  # noqa: E402
from OCP.gp import gp_Pnt  # noqa: E402
from OCP.TColgp import TColgp_Array1OfPnt  # noqa: E402
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal  # noqa: E402

from src.cad.step_xcaf import _graphic_params  # noqa: E402


def _polyline_edge(points):
    poles = TColgp_Array1OfPnt(1, len(points))
    for i, p in enumerate(points, 1):
        poles.SetValue(i, gp_Pnt(*p))
    knots = TColStd_Array1OfReal(1, len(points))
    mults = TColStd_Array1OfInteger(1, len(points))
    for i in range(1, len(points) + 1):
        knots.SetValue(i, float(i - 1))
        mults.SetValue(i, 2 if i in (1, len(points)) else 1)
    return BRepBuilderAPI_MakeEdge(Geom_BSplineCurve(poles, knots, mults, 1)).Edge()


def test_degree_one_bspline_passes_through_every_vertex():
    # 鋭い角（向きが反転する頂点）を含むストローク
    pts = [(0, 0, 0), (1, 0, 0), (0.2, 0.1, 0), (1.5, 2, 0), (0, 3, 0), (0.3, 0.2, 0), (2, 2, 0)]
    curve = BRepAdaptor_Curve(_polyline_edge(pts))
    sampled = [curve.Value(t) for t in _graphic_params(curve)]
    assert len(sampled) == len(pts)
    for p, q in zip(sampled, pts):
        assert p.Distance(gp_Pnt(*q)) < 1e-9
