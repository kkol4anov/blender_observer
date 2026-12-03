# blendlib — руководство по использованию

Актуально для `blendlib 1.4.4` и Blender `2.79`, 64-bit, little-endian.

`blendlib` — внутренняя Python-библиотека для прямого чтения и точечного редактирования файлов `.blend` без запуска Blender. Библиотека предназначена для производственного пайплайна Blender 2.79 и использует только стандартную библиотеку Python.

Версия `1.4.4` является финальной внутренней сборкой текущего этапа. Публикация в GitHub не требуется и не планируется.

## 0. Фактический статус 1.4.4

Закрытые и проверенные блоки:

- core `.blend` reader/writer: открытие, сохранение, SDNA, blocks, pointers, validation;
- объекты, meshes, materials, transforms, scene bases;
- Blender Internal / texture stack / images;
- packed image workflow: pack / replace / rename / unpack / clear to external PNG;
- Text datablocks;
- Font/Text Curve: изменение текста, многострочного текста, шрифта и текста+шрифта;
- animation read layer и link-level writer для Action/NLA;
- armature / bones / pose layer;
- constraints, modifiers, curves, particles, physics read layers;
- BGE / Logic Bricks read/write для проверенных типов Blender 2.79;
- direct linking: Mesh / Material / Group;
- linked Group instance через локальный Empty;
- Make Local для linked Mesh / Material / Group / Group instance.

Сознательно не закрыто в ветке Blender 2.79:

- drivers, DriverVar;
- NLA modifiers;
- F-Modifiers;
- node trees;
- generic Make Local для всех типов Blender ID;
- полноценный dependency graph clone произвольных библиотек;
- универсальный writer для всех редких/нестандартных data-block типов Blender.

## 1. Установка

Скопировать папку `blendlib/` в проект или добавить путь к ней в `PYTHONPATH`.

```text
my_project/
  blendlib/
    __init__.py
    blend.py
    sdna.py
    accessor.py
    block.py
    header.py
    listbase.py
    bge.py
    linking.py
    text_blocks.py
    ...
  my_script.py
```

Проверка версии:

```python
import blendlib
print(blendlib.__version__)
# 1.4.4
```

## 2. Открытие, сохранение, валидация

```python
from blendlib import BlendFile

bf = BlendFile.open("scene.blend")
print(bf.header.version_tuple())
print(bf.header.ptr_size)
print(bf.header.endian)

issues = bf.validate()
for issue in issues:
    print(issue)

bf.save("scene_patched.blend")
bf.close()
```

По умолчанию включён строгий режим совместимости с Blender 2.79:

```python
bf = BlendFile.open("scene.blend", strict_279=True)
```

Gzip-сжатые `.blend` распознаются автоматически.

## 3. Objects / Meshes / Materials

Объекты:

```python
for obj in bf.objects:
    print(obj.name, obj.type, obj.location, obj.rotation, obj.scale)
```

Изменение transforms:

```python
obj = next(o for o in bf.objects if o.name == "Cube")
obj.location = [1.0, 2.0, 3.0]
obj.scale = [2.0, 2.0, 2.0]
bf.save("moved.blend")
```

Meshes:

```python
for mesh in bf.meshes:
    print(mesh.name, mesh.totvert, mesh.totedge, mesh.totpoly, mesh.totloop)
    print(mesh.vertices()[:3])
    print(mesh.face_vertex_indices()[:3])
```

Materials / Blender Internal texture stack:

```python
for mat in bf.materials:
    print(mat.name)
    for slot in mat.texture_slots():
        tex = slot.texture()
        img = slot.image()
        print(slot.index, tex.name if tex else None, img.filepath if img else None)
```

## 4. Images и packed files

Image path remap:

```python
changed = bf.remap_image_paths({
    "//old/texture.png": "//new/texture.png",
})
print(changed)
bf.save("remapped.blend")
```

Packed image workflow:

```python
img = bf.images[0]

# Запаковать внешний файл в Image.packedfile.
img.pack_from_file("texture.png", store_path="//texture.png")

# Прочитать packed payload.
payload = img.packed_file().read_bytes()

# Перезаписать payload bytes.
img.packed_file().write_bytes(new_payload)

# Запаковать bytes напрямую и обновить path.
img.pack_bytes(new_payload, filepath="//texture_replaced.png")

# Запаковать новый файл и переименовать Image datablock под имя файла.
img.pack_from_file("packed_texture_B.png", store_path="//packed_texture_B.png", rename=True)

# Распаковать на диск.
img.unpack_to("/tmp/texture.png")

# Распаковать, обновить filepath и снять packed state.
img.unpack_to(
    "unpacked_texture_from_blendlib.png",
    update_filepath=True,
    clear_packed=True,
)

# Очистить packed reference без записи на диск.
img.clear_packed()
```

После `clear_packed()` Image и Texture datablocks остаются. Это нормальное поведение Blender: удаляется именно packed payload, а не контейнеры изображения/текстуры. Если нужно сохранить видимое изображение после распаковки, используйте `unpack_to(..., update_filepath=True, clear_packed=True)`, чтобы Image указывал на внешний PNG.

Ограничение: node materials не входят в scope ветки 2.79.

## 5. Text datablocks

`Text datablock` — это внутренний текстовый блок Blender, например для BGE Python Controller. Это не то же самое, что Text Curve object.

```python
txt = bf.create_text("startup.py", "print('hello')")
print(txt.name)
print(txt.body)

txt.body = "print('updated')"
bf.save("with_text.blend")
```

Для BGE Python Controller ссылка на Text block задаётся через pointer на `txt.block.old_ptr`.

## 6. Font / Text Curve objects

`Text Curve object` — объект сцены с `Object.type == Font/Text`, данные которого лежат в `Curve` datablock.

Изменить текст по имени объекта:

```python
bf = BlendFile.open("text_scene.blend")
text = bf.text_curve_by_object_name("TEXT_Basic")
text.body = "Changed text"
bf.save("text_changed.blend")
```

Изменить многострочный текст:

```python
text = bf.text_curve_by_object_name("TEXT_Multiline")
text.body = "Line 1
Line 2"
```

Работа через объект:

```python
obj = next(o for o in bf.objects if o.name == "TEXT_Basic")
obj.text_curve.body = "Changed text"
```

Посмотреть доступные шрифты:

```python
for font in bf.vfonts:
    print(font.name, font.filepath)
```

Назначить уже существующий в `.blend` шрифт:

```python
text_a = bf.text_curve_by_object_name("TEXT_FontA")
text_b = bf.text_curve_by_object_name("TEXT_FontB")

text_a.set_font_from_curve(text_b)
bf.save("font_changed.blend")
```

Изменить текст и шрифт вместе:

```python
text_a = bf.text_curve_by_object_name("TEXT_FontA")
text_b = bf.text_curve_by_object_name("TEXT_FontB")

text_a.body = "Changed font and text"
text_a.set_font_from_curve(text_b)
bf.save("text_and_font_changed.blend")
```

После смены шрифта `blendlib` пересчитывает `VFont.ID.us` по слотам `vfont`, `vfontb`, `vfonti`, `vfontbi`, чтобы в Blender UI не оставались stale user counts.

Ограничение: стабильный scope поддерживает назначение уже существующего `VFont` datablock. Создание нового `VFont` из внешнего `.ttf` напрямую не входит в финальный scope версии 1.4.4.

## 7. Animation layer

Поддерживается чтение:

- `AnimData`;
- `Action`;
- `FCurve`;
- `BezTriple` keyframes;
- `NlaTrack`;
- `NlaStrip`.

```python
for action in bf.actions:
    print(action.name, action.frame_range)
    for fc in action.fcurves:
        print(fc.rna_path, fc.array_index, fc.extrapolation_name)
        for key in fc.keyframes[:5]:
            print(key.co, key.interpolation_name)
```

Link-level writer для Action/NLA:

```python
obj = bf.objects[0]
walk = next(a for a in bf.actions if a.name == "Walk")
obj.set_action(walk)

strip = obj.nla_tracks[0].strips[0]
strip.action = walk
strip.influence = 1.0
strip.repeat = 2.0
strip.scale = 1.0
```

Ограничения ветки 2.79:

- drivers не реализуются;
- NLA modifiers не реализуются;
- topology writer для FCurve/keyframes не является финализированным API.

## 8. BGE / Logic Bricks

BGE writer закрыт для текущего пайплайна Blender 2.79.

Поддерживается:

- чтение game properties;
- изменение game properties;
- создание sensors/controllers/actuators;
- создание type-specific data block для проверенных типов;
- link `Sensor -> Controller`;
- link `Controller -> Actuator`;
- удаление bricks с очисткой dangling links;
- Text datablock для Python Controller;
- `validate_bge()`.

Минимальная цепочка:

```python
obj = next(o for o in bf.objects if o.name == "BGE_Empty")

s = obj.add_sensor("AUTO_Always", "ALWAYS")
c = obj.add_controller("AUTO_And", "AND")
a = obj.add_actuator(
    "AUTO_Motion",
    "OBJECT",
    data_values={"dloc": [0.05, 0.0, 0.0]},
)

s.link(c)
c.link(a)

assert bf.validate_bge() == []
bf.save("bge_patched.blend")
```

Python Controller:

```python
txt = bf.create_text(
    "AUTO_Python_Script",
    "# no-op script for Python Controller",
)

s = obj.add_sensor("AUTO_Always_Python", "ALWAYS")
py = obj.add_controller(
    "AUTO_Python",
    "PYTHON",
    data_values={"text": txt.block.old_ptr},
)
a = obj.add_actuator(
    "AUTO_Motion_Python",
    "OBJECT",
    data_values={"dloc": [0.0, 0.0, 0.05]},
)

s.link(py)
py.link(a)
```

Удаление bricks:

```python
obj.game.remove_controller("AUTO_Python")
obj.game.remove_actuator("AUTO_Motion_Python")
obj.game.remove_sensor("AUTO_Always_Python")
```

Удаление controller/actuator чистит входящие/исходящие links, чтобы в Logic Editor не оставались dangling links.

Проверенная support matrix BGE:

```text
Sensors:
Always, Delay, Keyboard, Mouse, Collision, Near, Radar,
Property, Random, Ray, Message, Joystick, Actuator

Controllers:
AND, OR, NAND, NOR, XOR, XNOR, Expression, Python

Actuators:
Object/Motion, Visibility, Action, Camera, Constraint, Edit Object,
Filter 2D, Game, Message, Parent, Property, Random, Scene,
Sound, State, Steering
```

Исключены из стабильной BGE matrix Blender 2.79: `Touch`, `Armature` sensors.

## 9. Linking: Library / Mesh / Material / Group

Direct Linking закрыт для текущего scope Blender 2.79.

Поддерживается:

- создание `LI` Library block;
- linked Mesh placeholder;
- linked Material placeholder;
- linked Group placeholder;
- visible linked Group instance через локальный Empty;
- относительные пути Blender вида `//library.blend`;
- отчёт по linked placeholders через `linked_id_report()`.

Создать linked Mesh / Material / Group:

```python
from blendlib import BlendFile, link_mesh, link_material, link_group

bf = BlendFile.open("linking_target_empty.blend")

link_mesh(bf, "//linking_library_source.blend", "LIB_Mesh_Cube")
link_material(bf, "//linking_library_source.blend", "LIB_Material_Red")
link_group(bf, "//linking_library_source.blend", "LIB_Group_Test")

bf.save("linked_stubs.blend")
```

Создать visible Group instance:

```python
from blendlib import link_group_instance

inst = link_group_instance(
    bf,
    "//linking_library_source.blend",
    "LIB_Group_Test",
    location=(3.0, 0.0, 0.0),
)

bf.save("linked_group_instance.blend")
```

Важно: group instance Empty создаётся clone-based способом из существующего локального Object. Не создавайте `Object` из полностью нулевого struct: Blender 2.79 может падать при открытии такого файла.

## 10. Make Local

Make Local закрывает scope Linking-раздела:

- linked Mesh;
- linked Material;
- linked Group;
- linked Group instance Empty;
- удаление `LI` и linked `ID` placeholders;
- копирование реальных `GR/OB/ME/MA` blocks из исходной библиотеки;
- remap указателей;
- `Object.dup_group` переназначается на локальный Group.

Make Local для group instance:

```python
from blendlib import BlendFile, make_group_instance_local

bf = BlendFile.open("linked_group_instance.blend")

result = make_group_instance_local(
    bf,
    "LIB_Group_Test",
    source_path="linking_library_source.blend",
)

print(result)
bf.save("made_local.blend")
```

Make Local для всей Library:

```python
from blendlib import make_library_local

result = make_library_local(
    bf,
    "//linking_library_source.blend",
    source_path="linking_library_source.blend",
)

bf.save("made_local.blend")
```

Стабильный scope Make Local:

```text
LI removal
linked ID placeholders removal
Group instance Empty retain + dup_group remap
Local Group copy
GroupObject list copy
Group member Object copy
Mesh copy with geometry DATA
Material copy with owned DATA
```

Не реализовано: generic Make Local для всех Blender ID types, name conflict resolution, actions/animation libraries, node trees, full dependency graph clone.

## 11. BlendProject

`BlendProject` удобен, когда нужно анализировать файл вместе с подключёнными библиотеками.

```python
from blendlib import BlendProject

proj = BlendProject.open("main_scene.blend")
print(len(proj.blends))
print(proj.unresolved_image_paths())
```

## 12. Safe mutation rules

`blendlib` умеет точечно менять known-safe поля и links, но не является полным Blender runtime.

Безопасные правила:

- работать с копией `.blend`, не с единственным оригиналом;
- применять writer только к явно поддержанным типам;
- после структурных операций открывать результат в Blender 2.79;
- не создавать произвольные data-block structs с нуля без эталона Blender 2.79;
- не включать в production workflow экспериментальные операции без ручной проверки.

Некорректно использовать `blendlib` как замену Blender runtime для:

- произвольного dependency graph rebuild;
- procedural creation любых типов Blender data-blocks;
- автоматического исправления битых `.blend` любой природы;
- портирования файлов между major-версиями Blender;
- node-based materials и современных Blender 3.x/4.x/5.x структур.

## 13. Рекомендуемый smoke test после патча

```python
from blendlib import BlendFile

bf = BlendFile.open("patched.blend")
print(len(bf.validate()))
print(bf.validate_bge() if hasattr(bf, "validate_bge") else [])
print(bf.summary())
bf.close()
```

Затем открыть файл в Blender 2.79 и проверить:

- файл не падает при открытии;
- нет критических ошибок в консоли;
- Logic Editor показывает BGE bricks корректно, если файл содержит BGE;
- linked group instance визуально разрешается, если файл содержит linked group;
- после Make Local в Outliner/Datablocks нет linked library, если она должна быть удалена;
- packed image действительно запакован или распакован согласно ожидаемому сценарию;
- Text Curve визуально содержит нужный текст и нужный шрифт.

## 14. Релизные документы

К финальной внутренней сборке относятся:

```text
README_INTERNAL.md
CHANGELOG_1_4_4.md
FINAL_RELEASE_REPORT_1_4_4.md
USAGE.md
blendlib_279_user_guide_1_4_4.docx
BGE_FINAL_REPORT_1_3_5.md
BGE_SUPPORT_MATRIX_279.md
bge_enum_report_279.md
LINKING_FINAL_REPORT_1_3_8.md
LINKING_REFERENCE_ANALYSIS_1_3_6.md
LINKING_SUPPORT_MATRIX_279.md
MAKE_LOCAL_REPORT_1_3_9.md
MAKE_LOCAL_SUPPORT_MATRIX_279.md
PACKED_FILES_REPORT_1_4_2.md
TEXT_CURVE_REPORT_1_4_3.md
```
