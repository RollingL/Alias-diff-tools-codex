# Alias API 核对清单（M0b / P01）

目标环境为 Windows 11 上的 Alias AutoStudio 2027.1，工作进程导入 `alias_api_om`。以下资料来自 Autodesk Product Help。Python 参考由 `alias_api` 生成，因此表中的 Python 签名均需由 P01 在部署机上复核。签名省略了 `self`，同类的 U/V 方法分别列出。C++ 名称留作接口检索线索。当前记录为文档核对结果，运行结果待回传。 [Python API 参考][reference] · [OpenModel 入门][intro] · [Plugin authoring][author]

## P01 核对方法

- 记录 CPython 版本、`.pyd` 路径、DLL 目录和导入结果。按表中的限定名逐项核对符号、枚举成员、属性与重载，优先读取运行时文档字符串与本机 `ODS/Common/python_api/stubs/alias_api_om/` 中随产品附带的签名。扩展函数无法由 `inspect.signature()` 读取时，继续查阅 `__doc__` 和存根。缺少签名证据时记录待确认。 [OpenModel 入门][intro] · [Plugin authoring][author]
- 区分名称缺失、签名差异和行为待验证。回传报告只展开缺失、差异和待确认项。P02–P15 验证实际行为。重复获取的 Alias 包装器用 `==` 判断是否代表同一个对象。节点分派先调用 `type()`，再做 `as_*_ptr()` 转换。状态结果直接与 `AlStatusCode` 比较。 [Plugin authoring][author]

## 有 Python 参考的符号

| 探针 | 符号与已查签名 | 部署机验证重点 |
| --- | --- | --- |
| P01–P02 初始化与枚举 | `set_license_information(product_key, product_version)`（OpenModel 指南示例，参数类型、返回值和可选参数待核）；`initialize_universe() -> int`；`AlStatusCode.Success`、`InvalidLicense`、`InvalidWireFile` | 先设置许可证信息，再初始化。C++ 参考的 `966S1` 和 `2027.0.0.F` 是示例，实际 2027.1 参数和离线授权由 P02 验证。 [OpenModel 入门][intro] · [initialize_universe][init] · [AlStatusCode][status] · [许可证][licensing] · [C++ AlUniverse][cpp-universe] |
| P04、P06–P09、P11 文件 I/O | `retrieve(file_name: str) -> int`；`store(file_name: str, dag_node: AlDagNode = None) -> int`；`delete_all(objs: Sequence[AlObject]) -> int` | `retrieve` 会追加数据，两次独立加载适合放在不同进程。Python 的 `delete_all` 删除传入列表中的对象。验证 `store` 全场景、子树和中文路径行为，子树模式也记录变换所需的祖先。 [retrieve][retrieve] · [store][store] · [delete_all][delete-all] |
| P04、P06–P07、P14 DAG | `first_dag_node() -> AlDagNode`；`AlDagNode.next_node() -> AlDagNode`、`parent_node() -> AlGroupNode`；`AlGroupNode.child_node() -> AlDagNode`；候选 `get_top_dag_nodes() -> list[AlDagNode]`、`get_children(arg0: AlGroupNode) -> list[AlDagNode]` | 确认首节点、兄弟、子节点与空节点返回方式，比较两次加载的遍历顺序。 [first_dag_node][first-dag] · [AlDagNode][dag] · [AlGroupNode][group] · [get_top_dag_nodes][top-dags] · [get_children][children] |
| P04 类型与节点属性 | `AlObject.type() -> AlObjectType`，`name: str`；`AlObject.as_group_node_ptr() -> AlGroupNode`、`as_surface_node_ptr() -> AlSurfaceNode`、`as_shell_node_ptr() -> AlShellNode`、`as_face_node_ptr() -> AlFaceNode`；`AlObjectType.GroupNodeType`、`SurfaceNodeType`、`ShellNodeType`、`FaceNodeType`、`SubdivType`、`CurveNodeType`、`MeshNodeType`、`PolysetNodeType`、`ConstructionPlaneType` | 对真实和合成节点记录 `type()`。Python 枚举表列出了 `SubdivType`，`AlSubdivNode` 实际返回的枚举成员及转换路径需核对。 [AlObject][object] · [AlObjectType][object-type] · [AlSubdivNode][subdiv-node] |
| P03–P04、P09 变换和方向 | `AlDagNode.local_transformation_matrix()`、`global_transformation_matrix()`，均返回 `tuple[int, Matrix4]`，均有接收 `AlTM` 并返回 `int` 的重载；`AlTM.get_tm() -> tuple[int, Matrix4]`；`AlDagNode.get_surface_orientation() -> tuple[int, int]` | 官方矩阵说明采用行向量右乘。用带父级变换和已知平移的合成数据确认返回布局、局部与世界坐标及法线方向。 [AlDagNode][dag] · [AlTM][tm] |
| P03–P06 曲面元数据 | `AlSurfaceNode.surface() -> AlSurface`；`AlSurface.u_degree()`、`v_degree()`、`u_number_of_cvs()`、`v_number_of_cvs()` 均返回 `int`；`u_form()`、`v_form()` 返回 `AlCurveFormType`；`real_u_knot_vector()`、`real_v_knot_vector()`、`u_knot_vector()`、`v_knot_vector()` 均返回 `list[float]` | 核对完整节点向量端点重复、周期曲面、计数及枚举值。 [AlSurfaceNode][surface-node] · [AlSurface][surface] |
| P03–P06 控制点与权重 | `AlSurface.get_cv_pos(arg0: SupportsInt, arg1: SupportsInt) -> Point3`、`first_cv() -> AlSurfaceCV`、`iter_cvs_u() -> AlSurfaceCVIteratorU`、`iter_cvs_v() -> AlSurfaceCVIteratorV`；`AlSurfaceCV.unaffected_position()`、`world_position()` 均返回 `tuple[int, ControlPoint]`；`next_in_u()`、`next_in_v()` 均返回 `AlSurfaceCV`；`u_index()`、`v_index()` 均返回 `int`；`ControlPoint.x`、`y`、`z`、`w` 为 `float` 属性 | `get_cv_pos` 读取未变换的三维位置。用带权重接口验证坐标是否已乘权重、遍历顺序以及世界变换和单位，尤其要覆盖周期曲面的重复点。 [AlSurface][surface] · [AlSurfaceCV][cv] · [ControlPoint][control] |
| P03 合成形状与交叉验证 | `AlSurface.create_sphere(center: Vec3, radius: SupportsFloat) -> int`；`create_cylinder(bottom: Vec3, top: Vec3, radius: SupportsFloat) -> int`；`create(u_deg, v_deg, u_form, v_form, u_knot_vector, v_knot_vector, u_num_control_pts, v_num_control_pts, control_points) -> int`；`AlSurfaceNode.create(surface: AlSurface) -> int`；`linear_units(type: Type) -> LinearUnit`、`linear_scale(type: Type) -> float`；`surface_eval_point(arg0: AlSurface, arg1: UV) -> Point3`、`surface_eval_closest_point(arg0: AlSurface, arg1: Point3) -> UV` | 用球面和圆柱面的解析误差判定约定。`surface_eval_point` 可用于交叉核对，`surface_eval_closest_point` 可单独核实覆盖情况。长度比例依靠已知尺寸的样本验证。 [AlSurface][surface] · [AlSurfaceNode][surface-node] · [linear_units][units] · [linear_scale][scale] · [surface_eval_point][eval] · [surface_eval_closest_point][closest] |
| P04–P05 裁剪和面上曲线 | `AlSurface.trimmed() -> int`、`is_point_active(u: SupportsFloat, v: SupportsFloat) -> int`、`get_curves_on_surface() -> list[AlCurveOnSurface]`、`untrim(all_stages: SupportsInt = True) -> int`；`AlCurveOnSurface.number_of_control_points() -> int`、`control_point(index: SupportsInt) -> tuple[int, CurveOnSurfaceControlPoint]`、`next_curve_on_surface() -> AlCurveOnSurface` | 核对有效区域状态与孔洞。面上曲线列表能否完整重构实际裁剪环，需与裁剪区域链及 `is_point_active` 交叉核验。 [AlSurface][surface] · [AlCurveOnSurface][cos] |
| P04–P05 壳与平面 | `AlShellNode.shell() -> AlShell`、`AlShell.shell_node() -> AlShellNode`；`AlFaceNode.first_face() -> AlFace`；`AlFace.next_face() -> AlFace`；`AlFaceNode.convert_to_trimmed_surface(world_space: SupportsInt = False) -> AlSurface`；`AlObject.as_plane_attributes_ptr() -> AlPlaneAttributes`；`AlPlaneAttributes.coefficients() -> tuple[int, float, float, float, float]`、`center_point() -> tuple[int, Point3]` | 确认壳内曲面入口和平面（平面曲面、平面面对象、构造平面分别统计）的实际表示。`AlFace` 的 Python 文档将其基类列为 `AlObject`，正文又描述继承 `AlCurve` 方法。运行时验证 `degree()`、`form()`、`number_of_cvs()`、`real_knot_vector()` 和 `first_cv()` 在 `AlFace` 实例上的可用性。仅在隔离的场景中验证转换行为。 [AlShellNode][shell-node] · [AlShell][shell] · [AlFaceNode][face-node] · [AlFace][face] · [AlCurve][curve] · [AlPlaneAttributes][plane] · [AlConstructionPlane][construction-plane] |
| P04、P09、P14 图层与材质 | `AlDagNode.layer() -> AlLayer`；`first_layer() -> AlLayer`；`AlLayer.next_layer() -> AlLayer`、`name: str`、`invisible() -> int`、`symmetric() -> int`、`get_assigned_nodes() -> list[AlDagNode]`；`AlSurface.get_shaders() -> list[AlShader]`；`AlShell.first_shader()`、`AlFace.first_shader()` 均返回 `AlShader`，各有 `next_shader(shader: AlShader) -> AlShader`；`node_first_shader(node: AlDagNode) -> AlShader`；`AlShader.name: str` | 核对图层可见性与几何自身可见性的表示，材质按节点类型读取。官方指南明确图层列表可包含镜像几何；P14 对照独立 DAG 遍历，核对镜像是否也出现。 [AlDagNode][dag] · [first_layer][first-layer] · [AlLayer][layer] · [AlShader][shader] · [node_first_shader][node-shader] · [Plugin authoring][author] |
| P09–P10 剪枝和构建历史 | `AlDagNode.delete_object() -> int`；`AlGroupNode.create() -> int`、`add_child_node(child_node: AlDagNode) -> int`；模块级 `has_history(node: AlDagNode) -> bool`、`delete_history(node: AlDagNode) -> None`，后者另有 `Sequence[AlDagNode]` 重载；`AlSurface.is_construction_history_resulting_surface() -> int` | 先查已记录的模块级历史接口，再核对 2027.1 的节点成员候选。在独立场景中检查移除历史或输入后的几何和导出结果。 [AlDagNode][dag] · [AlGroupNode][group] · [has_history][has-history] · [delete_history][delete-history] · [AlSurface][surface] |
| P13 Subdiv 控制笼 | `AlSubdivNode.subdiv() -> AlSubdiv`；`AlSubdiv.create(vertices: Sequence, faces: Sequence, creased_edges: object = None) -> AlSubdiv`；`read_vertices() -> list[float]`、`read_faces() -> list`、`read_face_vertex_counts() -> list[int]`、`read_face_vertex_indices() -> list[int]`、`read_creased_edges() -> list[AlCreasedInfo]`；`AlCreasedInfo.face_id: int`、`element_id: int`、`crease_weight: float` | 核对构造、顶点空间、面索引及折痕权重。验证在带变换的节点上读取位置的一致性。 [AlSubdivNode][subdiv-node] · [AlSubdiv][subdiv] · [AlCreasedInfo][crease] |
| P13 Subdiv 替代遍历与极限面 | `AlSubdiv.vertices() -> _AlSubdivVertexIterator`、`faces() -> _AlSubdivFaceIterator`、`edges(unique: bool = True) -> list[AlSubdivEdge]`、`world_position(vertex: AlSubdivVertex) -> Point3`；`AlSubdivVertex.position() -> Point3`；`AlSubdivTopo.face_vertices(face: AlSubdivFace) -> list[AlSubdivVertex]`；`AlSubdiv.limit_surface_count(face: AlSubdivFace) -> int`、`limit_surface(face: AlSubdivFace, quadrant: SupportsInt = 0) -> AlSurface`、`limit_surfaces(face: AlSubdivFace) -> list[AlSurface]` | 确认控制笼索引、唯一边与多边形补丁。验证极限面有无、返回类型和几何，用新获取的句柄读取变更后的控制笼。 [AlSubdiv][subdiv] · [AlSubdivVertex][subdiv-vertex] · [AlSubdivEdge][subdiv-edge] · [AlSubdivFace][subdiv-face] · [AlSubdivTopo][topo] |
| P15 诊断着色 | `AlDagNode.diag_color: tuple[int, int, int, int]`；`AlDagNode.reset_diag_color() -> None` | 读写四通道颜色，以 0–255 为分量范围。另存后重新加载核对持久化，通过 P12 检查 VRED 导入效果。 [AlDagNode][dag] · [Plugin authoring][author] |

## 需要查找 OpenModel 绑定的接口

| 探针 | 已有线索 | 待核对能力 |
| --- | --- | --- |
| P03–P06 曲面评估和批量 CV | C++ `AlSurface::eval`、`area`、`CVsWorldPosition`、`CVsUnaffectedPosition` 与包含重复点的 `*InclMultiples` 变体。 [C++ AlSurface][cpp-surface] | 从本机存根搜索对应接口。找不到批量接口时，测量逐点接口的速度。类级求值和面积为可选诊断。 |
| P04–P05 裁剪区域与壳内面 | C++ `AlSurface::firstTrimRegion`、`AlShell::firstTrimRegion`；`AlTrimRegion::nextRegion`、`firstBoundary`；`AlTrimBoundary::nextBoundary`、`firstCurve`；`AlTrimCurve::nextCurve`、`CVsUVPosition`、`realKnotVector`。 [C++ AlSurface][cpp-surface] · [C++ AlShell][cpp-shell] · [C++ AlTrimRegion][cpp-region] · [C++ AlTrimBoundary][cpp-boundary] · [C++ AlTrimCurve][cpp-trim] | 查找区域、外环、孔洞以及每条 UV 曲线端点、阶数、节点、控制点和权重的访问方式。区分无裁剪与接口缺失。 |
| P04 持久 ID | C++ `AlTrimRegion::hasPersistentID`、`persistentID` 等类相关接口。官方指出首次查询可创建 ID，复制和重复加载可能共享 ID。 [C++ AlTrimRegion][cpp-region] · [C++ AlPersistentID][cpp-id] | 查找节点及几何的无副作用存在性检查。只在已有 ID 获得确认后读取值。记录共享 ID 和无法确认覆盖的情况。 |
| P04 节点可见性和 Subdiv 分派 | 已查 `AlLayer.invisible()` 与 `AlSubdivNode.type()`；C++ `AlSubdivNode` 继承 `AlGroupNode`。 [AlDagNode][dag] · [AlLayer][layer] · [AlSubdivNode][subdiv-node] · [C++ AlSubdivNode][cpp-subdiv-node] | 查找节点自身的可见性读取入口，确认 `AlSubdivNode` 在通用遍历返回值上的包装类型和安全转换路径。 |
| P10 历史控制 | 2027.1 的说明列出 `AlDagNode::hasHistory`、`deleteHistory`、`zeroTransform`。 [2027.1 API 更新][update] | 核对 Python 是否暴露对应成员，以及和模块级历史接口的行为差异。 |

P08 在临时文件上重开另存结果，P09、P10、P11 和 P15 的写操作也只使用临时或新建文件。P12 在部署机上手动导入 P09 或 P15 的输出，需要 VRED 2027.1 的实测记录。

M0b-r2 用 `AlSurface.get_cv_pos` 独立核对迭代顺序恢复出的控制点网格，并检查 `AlSurface.get_cv` 候选。Python 文档提到 `first_trim_region()`，实际使用需核对 OpenModel 运行时。COS 的 `in_trim()` 只表示曲线是否参与裁剪，无法给出其区域、边界归属或顺序。C++ 路径已记录文档接口，P01 会盘点部署机 SDK 头文件、示例和库。 [AlSurface][surface] · [AlCurveOnSurface][cos] · [C++ AlTrimRegion][cpp-region] · [Alias SDK 目录][sdk]

M0b-r4 核对保留曲面在另存前后的着色器与纹理树。用 `AlShader.first_texture()`、`next_texture(texture)` 遍历，嵌套纹理使用 `AlTexture` 对应方法。只有能从保留曲面的着色器追踪到的 `AlTexture.texture_node()` 才作为已确认的纹理变换依赖。接口缺失会使核验标为不完整。 [AlShader][shader] · [AlTexture][texture] · [AlTextureNode][texture-node]

探针使用的补充绑定也列入 P01 清单。P03 包含 `Vec3`、`ControlPoint` 构造及 `AlDagNode.set_translation`，P05 检查 `AlTrimBoundary.convert_to_uv_polyline` 候选，P09 包含图层与材质创建和分配，P10 在可用时以 `AlToolSurfaceFillet.load_from_history` 和 `.nodes` 尝试定位真实输入，P13 包含 `AlSubdiv.create_from_face_topology` 和 `delete_object`，P14 在合成图层上测试 `AlLayer.symmetric` 属性。 [AlDagNode][dag] · [AlLayer][layer] · [AlShader][shader] · [AlToolSurfaceFillet][fillet] · [AlSubdiv][subdiv]

[reference]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=Alias_Python_Documentation_Alias_Python_Documentation_html
[intro]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=guides-introduction
[author]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=guides-plugin-authoring
[init]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.initialize_universe
[status]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlStatusCode
[licensing]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=Alias_API_Using_the_API_Licensing_OpenModel_OpenAlias_html
[cpp-universe]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-780C0D3F-69CE-47CA-A11C-4D973F0600E5
[retrieve]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.retrieve
[store]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.store
[delete-all]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.delete_all
[first-dag]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.first_dag_node
[dag]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlDagNode
[group]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlGroupNode
[top-dags]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.get_top_dag_nodes
[children]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.get_children
[object]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlObject
[object-type]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlObjectType
[tm]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlTM
[surface-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSurfaceNode
[surface]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSurface
[cv]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSurfaceCV
[control]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.ControlPoint
[units]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.linear_units
[scale]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.linear_scale
[eval]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.surface_eval_point
[closest]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.surface_eval_closest_point
[cos]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlCurveOnSurface
[shell-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlShellNode
[shell]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlShell
[face-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlFaceNode
[face]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlFace
[curve]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlCurve
[plane]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlPlaneAttributes
[construction-plane]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlConstructionPlane
[first-layer]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.first_layer
[layer]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlLayer
[shader]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlShader
[node-shader]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.node_first_shader
[has-history]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.has_history
[delete-history]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.delete_history
[subdiv-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdivNode
[subdiv]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdiv
[crease]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlCreasedInfo
[subdiv-vertex]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdivVertex
[subdiv-edge]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdivEdge
[subdiv-face]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdivFace
[topo]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlSubdivTopo
[cpp-surface]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-47617202-4EC2-4BC1-8F72-84FAEF0BE054
[cpp-shell]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-B9419867-AEF6-47E4-8296-00172B2E8C4B
[cpp-region]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-EA461F13-0A89-4C03-9E25-DBC38115E857
[cpp-boundary]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-A265B0DD-BC5B-4BF7-9455-185107D1D75E
[cpp-trim]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-8BB938D7-B467-451A-A49E-435E5667B2EB
[cpp-id]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-76635A9F-3A66-4588-88E5-5591E80337F0
[cpp-subdiv-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-BB395C76-227D-4334-AB33-37DBE8FDF5BF
[update]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=wn-alias-python-api-2027-1
[fillet]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlToolSurfaceFillet
[sdk]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=GUID-D30582F6-3797-4A81-BCE9-8B7532537B5A
[texture]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlTexture
[texture-node]: https://help.autodesk.com/view/ALIAS/2027/ENU/?guid=alias_api.AlTextureNode
