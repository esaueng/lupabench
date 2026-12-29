#include <BRepAlgoAPI_Cut.hxx>
#include <BRepPrimAPI_MakeBox.hxx>
#include <BRepPrimAPI_MakeCylinder.hxx>
#include <STEPControl_Writer.hxx>
int main() {
  const auto box = BRepPrimAPI_MakeBox(10, 20, 30).Shape();
  const auto drill = BRepPrimAPI_MakeCylinder(
                         gp_Ax2(gp_Pnt(5, 10, -1), gp_Dir(0, 0, 1)), 2, 32)
                         .Shape();
  auto shape = BRepAlgoAPI_Cut(box, drill).Shape();
  STEPControl_Writer writer;
  if (writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone)
    return 1;
  return writer.Write("drilled.step") == IFSelect_RetDone ? 0 : 1;
}
