#include <QObject>
int main(int argc, char**) {
  auto* a = new QObject();
  auto* b = new QObject();
  auto* child = new QObject(argc > 1 ? a : b);
  child->parent();
  delete a;
  delete b;
  return 0;
}
